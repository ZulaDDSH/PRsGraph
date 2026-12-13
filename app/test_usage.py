import io
import json
import os
import tempfile
import time
import urllib.error
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import usage

OC_KEY = "oc_sk_" + "x" * 20
CL_TOKEN = "claude-token-" + "y" * 20


class Response:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.data


def http_error(code):
    return urllib.error.HTTPError("https://example.invalid", code, "no", {}, io.BytesIO(b'{"error": "' + OC_KEY.encode() + b'"}'))


OPENCODE = {"usage": {"rolling": {"percent": 38, "resetsAt": "2026-11-25T21:00:00Z"}, "weekly": {"percent": 61.5, "resetsAt": "2026-11-30T00:00:00Z"},
                      "monthly": {"status": "rejected"}, "other": {"percent": 1}}}
CLAUDE = {"five_hour": {"utilization": 12.0, "resets_at": "2026-11-25T22:00:00+00:00"}, "seven_day": {"utilization": 47.0, "resets_at": "2026-11-28T10:00:00Z"},
          "seven_day_opus": None, "seven_day_sonnet": {"utilization": 30, "resets_at": None}, "extra_usage": {"is_enabled": False, "utilization": 3}}


class Usage(Base):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        self.secrets = {}
        self.calls = []
        self.answers = {}
        usage.CACHE.clear()
        usage.SEEN["windows"] = None
        usage.RENEWED["at"] = 0
        patches = [mock.patch.object(pr, "DATA", self.tmp / "data"), mock.patch.dict(os.environ, {"HOME": str(self.home), "OPENCODE_API_KEY": ""}),
                   mock.patch.object(pr, "read_secret", lambda name: self.secrets.get(name, "")),
                   mock.patch("urllib.request.urlopen", self.urlopen)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def urlopen(self, req, timeout=None):
        self.calls.append((req.full_url, dict(req.header_items())))
        answer = self.answers.get(req.full_url)
        if callable(answer):
            answer = answer(dict(req.header_items()))
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            raise urllib.error.URLError(ConnectionRefusedError())
        return Response(answer)

    def login(self, **extra):
        oauth = dict({"accessToken": CL_TOKEN, "refreshToken": "r" * 30, "expiresAt": int((time.time() + 3600) * 1000), "scopes": ["user:inference", "user:profile"]}, **extra)
        (self.home / ".claude" / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}))

    def route(self, query=""):
        code, body = pr.GET_ROUTES["/review/api/usage"](query)
        self.assertEqual(code, 200)
        text = json.dumps(body)
        for secret in (OC_KEY, CL_TOKEN):
            self.assertNotIn(secret, text)
        return {p["name"]: p for p in body["providers"]}

    def test_reads_opencode_windows_with_the_server_key(self):
        self.secrets["opencode-api-key"] = OC_KEY
        self.answers[usage.OPENCODE_USAGE_URL] = OPENCODE
        oc = self.route()["OpenCode"]
        self.assertTrue(oc["ok"])
        self.assertEqual(oc["source"], "api")
        self.assertEqual([w["id"] for w in oc["windows"]], ["rolling", "weekly", "monthly"])
        self.assertEqual(oc["windows"][0]["used_percent"], 38)
        self.assertEqual(oc["windows"][0]["resets_at"], 1795640400)  # 2026-11-25 21:00 UTC
        self.assertEqual(oc["windows"][2], {"id": "monthly", "label": "This month", "used_percent": None, "resets_at": None, "status": "rejected"})
        url, headers = next(c for c in self.calls if c[0] == usage.OPENCODE_USAGE_URL)
        self.assertEqual(headers["Authorization"], "Bearer " + OC_KEY)

    def test_opencode_without_a_key_or_refused(self):
        oc = self.route()["OpenCode"]
        self.assertFalse(oc["configured"])
        self.assertFalse(any(c[0] == usage.OPENCODE_USAGE_URL for c in self.calls))
        usage.CACHE.clear()
        self.secrets["opencode-api-key"] = OC_KEY
        self.answers[usage.OPENCODE_USAGE_URL] = http_error(401)
        oc = self.route()["OpenCode"]
        self.assertTrue(oc["configured"])
        self.assertFalse(oc["ok"])
        self.assertIn("HTTP 401", oc["error"])
        usage.CACHE.clear()
        self.answers[usage.OPENCODE_USAGE_URL] = {"usage": {}}
        self.assertIn("without usage windows", self.route()["OpenCode"]["error"])
        usage.CACHE.clear()
        self.answers[usage.OPENCODE_USAGE_URL] = http_error(404)
        self.assertIn("OpenCode Go", self.route()["OpenCode"]["error"])

    def test_reads_claude_plan_usage_with_the_login(self):
        self.login()
        self.answers[usage.CLAUDE_USAGE_URL] = CLAUDE
        cl = self.route()["Claude"]
        self.assertTrue(cl["ok"])
        self.assertEqual([(w["id"], w["used_percent"]) for w in cl["windows"]], [("five_hour", 12), ("seven_day", 47), ("seven_day_sonnet", 30)])
        url, headers = next(c for c in self.calls if c[0] == usage.CLAUDE_USAGE_URL)
        self.assertEqual(headers["Authorization"], "Bearer " + CL_TOKEN)
        self.assertEqual(headers["Anthropic-beta"], "oauth-2025-04-20")

    def test_claude_fractions_and_extra_usage(self):
        windows = usage.parse_claude({"five_hour": {"utilization": 0.25}, "extra_usage": {"is_enabled": True, "utilization": 0.5}})
        self.assertEqual([(w["id"], w["used_percent"]) for w in windows], [("five_hour", None), ("extra_usage", None)])
        mixed = usage.parse_claude({"five_hour": {"utilization": 0.5}, "seven_day": {"utilization": 12.0}})
        self.assertEqual([(w["id"], w["used_percent"]) for w in mixed], [("five_hour", None), ("seven_day", 12)])
        self.assertEqual(usage.parse_claude({"five_hour": {"utilization": 1}}), [usage.window("five_hour", "5-hour window", None, None)])
        self.assertEqual(usage.parse_claude({"five_hour": {"utilization": 0}}), [usage.window("five_hour", "5-hour window", 0, None)])
        self.assertEqual(usage.parse_claude("nope"), [])

    def test_the_secret_token_is_used_first_and_falls_back_to_what_runs_reported(self):
        self.login()
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.answers[usage.CLAUDE_USAGE_URL] = http_error(403)
        reset = int(time.time()) + 7200
        usage.observe_stream("\n".join([
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning", "rateLimitType": "five_hour", "utilization": 0.81, "resetsAt": reset}}),
            json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "seven_day_opus", "resetsAt": reset}}),
            json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "seven_day", "utilization": 0.1, "resetsAt": int(time.time()) - 5}}),
            '{"type": "rate_limit_event", broken', json.dumps({"type": "result", "result": "x"})]), account=usage.claude_account())
        cl = self.route()["Claude"]
        self.assertTrue(cl["ok"])
        self.assertEqual(cl["source"], "runs")
        self.assertIn("HTTP 403", cl["note"])
        self.assertIn("claude login", cl["note"])
        self.assertEqual([(w["id"], w["used_percent"], w.get("status")) for w in cl["windows"]],
                         [("five_hour", 81, None), ("seven_day_opus", None, "limit reached")])
        self.assertTrue((self.tmp / "data" / "usage-seen.json").is_file())
        usage.SEEN["windows"] = None  # a restart reads them back from the data folder
        self.assertEqual(len(usage.claude_from_runs(account=usage.claude_account())[0]), 2)

    def test_claude_not_signed_in_expired_or_without_scope(self):
        cl = self.route()["Claude"]
        self.assertFalse(cl["configured"])
        usage.CACHE.clear()
        self.login(expiresAt=int((time.time() - 60) * 1000))
        cl = self.route()["Claude"]
        self.assertTrue(cl["configured"])
        self.assertFalse(cl["ok"])
        self.assertIn("renew", cl["error"])
        self.assertFalse(any(c[0] == usage.CLAUDE_USAGE_URL for c in self.calls))
        usage.CACHE.clear()
        self.login(scopes=["user:inference"])
        self.assertIn("not allowed", self.route()["Claude"]["error"])
        (self.home / ".claude" / ".credentials.json").write_text("not json")
        self.assertEqual(usage.claude_credentials(), (None, None, None))

    def test_readings_are_cached_and_refresh_is_limited(self):
        self.secrets["opencode-api-key"] = OC_KEY
        self.answers[usage.OPENCODE_USAGE_URL] = OPENCODE
        count = lambda: sum(1 for c in self.calls if c[0] == usage.OPENCODE_USAGE_URL)
        first = self.route()["OpenCode"]
        self.route()
        self.route("refresh=1")
        self.assertEqual(count(), 1)
        self.assertLessEqual(abs(first["read_at"] - time.time()), 2)
        usage.CACHE["opencode"]["at"] -= usage.REFRESH_SECONDS
        self.route()
        self.assertEqual(count(), 1)
        self.route("refresh=1")
        self.assertEqual(count(), 2)
        usage.CACHE["opencode"]["at"] -= usage.CACHE_SECONDS
        self.route()
        self.assertEqual(count(), 3)

    def test_a_bug_in_a_reader_is_logged_not_raised(self):
        with mock.patch.dict(usage.READERS, {"claude": lambda: 1 / 0}), mock.patch.object(usage.errorlog, "report") as report:
            cl = self.route()["Claude"]
        self.assertFalse(cl["ok"])
        self.assertIn("Logs page", cl["error"])
        report.assert_called_once()

    def test_run_claude_records_limits_only_for_claude_models(self):
        line = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour", "utilization": 0.2}})
        done = json.dumps({"type": "result", "result": "review text", "usage": {}})

        class Out:
            returncode, stdout, stderr = 0, line + "\n" + done, ""

        def fake_cli(*args, **kwargs):
            if kwargs["on_line"] is not None:
                kwargs["on_line"](line)
            return Out()

        with mock.patch.object(pr, "cli_run", fake_cli), mock.patch.object(pr, "claude_env", lambda m=None: {}), mock.patch.object(usage, "observe") as seen:
            pr.run_claude("p", "s", "sonnet", "low", None)
            self.assertEqual(seen.call_count, 1)
            if pr.OPENCODE_MODELS:
                pr.run_claude("p", "s", "oc_x", "low", None)
                self.assertEqual(seen.call_count, 1)

    def test_run_claude_records_rate_limits_before_failed_exit(self):
        line = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour", "utilization": 0.2}})

        class Out:
            returncode, stdout, stderr = 1, "", "failed"

        def failed_cli(*args, **kwargs):
            kwargs["on_line"](line)
            return Out()

        with mock.patch.object(pr, "cli_run", failed_cli), mock.patch.object(pr, "claude_env", lambda m=None: {}), mock.patch.object(usage, "observe") as seen:
            with self.assertRaises(RuntimeError):
                pr.run_claude("p", "s", "sonnet", "low", None)
            seen.assert_called_once()

    def seen_five_hour(self):
        usage.observe({"status": "allowed_warning", "rateLimitType": "five_hour", "utilization": 0.81, "resetsAt": int(time.time()) + 7200}, account=usage.claude_account())

    def token_without_usage_and_a_login(self, reset, **login):
        """A setup token that may not read usage, a run on it reporting when its week resets, and a `claude login` that may read usage."""
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.login(accessToken="login-token", **login)
        run_reset = int(time.time()) + 86400
        usage.observe({"status": "allowed", "rateLimitType": "seven_day", "resetsAt": run_reset}, account=usage.claude_account())
        answer = {"seven_day": {"utilization": 47.0, "resets_at": run_reset + reset}}
        self.answers[usage.CLAUDE_USAGE_URL] = lambda h: answer if h["Authorization"] != "Bearer " + CL_TOKEN else http_error(403)

    def test_a_login_of_the_same_account_reads_the_usage_the_token_may_not(self):
        self.token_without_usage_and_a_login(reset=30)
        cl = self.route()["Claude"]
        self.assertEqual((cl["source"], [w["used_percent"] for w in cl["windows"]]), ("api", [47]))

    def test_a_login_of_another_account_is_never_shown(self):
        self.token_without_usage_and_a_login(reset=82800)
        cl = self.route()["Claude"]
        self.assertEqual((cl["source"], cl["windows"][0]["used_percent"]), ("runs", None))
        self.assertIn("another account", cl["note"])

    def test_a_login_is_not_shown_before_a_run_confirms_the_account(self):
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.login(accessToken="login-token")
        self.answers[usage.CLAUDE_USAGE_URL] = lambda h: CLAUDE if h["Authorization"] == "Bearer login-token" else http_error(403)
        cl = self.route()["Claude"]
        self.assertEqual((cl["ok"], cl["windows"]), (False, []))
        self.assertIn("confirm", cl["error"])

    def test_an_expired_login_is_renewed_without_the_token_and_not_over_and_over(self):
        self.token_without_usage_and_a_login(reset=0, expiresAt=int((time.time() - 60) * 1000))
        runs = []

        def cli(cmd, **kwargs):
            self.assertEqual((os.listdir(kwargs["cwd"]), cmd[cmd.index("--setting-sources") + 1], cmd[cmd.index("--tools") + 1]), ([], "user", ""))
            runs.append(kwargs["env"])
            self.login(accessToken="renewed-login-token")

        with mock.patch.object(usage.subprocess, "run", cli):
            cl = self.route()["Claude"]
        self.assertEqual((cl["source"], len(runs)), ("api", 1))
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", runs[0])
        usage.CACHE.clear()
        self.login(accessToken="login-token", expiresAt=int((time.time() - 60) * 1000))
        with mock.patch.object(usage.subprocess, "run", side_effect=OSError) as again:
            cl = self.route()["Claude"]
        self.assertEqual((cl["source"], again.call_count), ("runs", 0))
        self.assertIn("renew", cl["note"])

    def test_runs_reported_under_one_credential_are_not_shown_for_another(self):
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.answers[usage.CLAUDE_USAGE_URL] = http_error(403)
        self.seen_five_hour()
        first = self.route()["Claude"]
        self.assertEqual((first["source"], [w["id"] for w in first["windows"]]), ("runs", ["five_hour"]))
        self.secrets["claude-oauth-token"] = "other-token-" + "z" * 20
        other = self.route()["Claude"]
        self.assertEqual((other["ok"], other["windows"]), (False, []))
        self.assertIn("No Claude run on the server has reported its limits yet", other["error"])
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.assertEqual(self.route()["Claude"]["source"], "runs")
        for text in ((self.tmp / "data" / "usage-seen.json").read_text(), usage.claude_account()):
            self.assertNotIn(CL_TOKEN, text)

    def test_running_cli_keeps_launch_token_identity_after_configuration_changes(self):
        token_b = "synthetic-replacement-token-" + "b" * 20
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.answers[usage.CLAUDE_USAGE_URL] = http_error(403)
        event = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.81, "resetsAt": int(time.time()) + 7200}})
        def cli(*args, **kwargs):
            self.assertEqual(kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"], CL_TOKEN)
            self.secrets["claude-oauth-token"] = token_b
            kwargs["on_line"](event)
            return mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "review text", "usage": {}}), stderr="")
        with mock.patch.object(pr, "cli_run", side_effect=cli):
            pr.run_claude("p", "s", "sonnet", "low", None)
        self.assertEqual(self.route()["Claude"]["windows"], [])
        self.secrets["claude-oauth-token"] = CL_TOKEN
        original = self.route()["Claude"]
        self.assertEqual((original["source"], original["windows"][0]["used_percent"]), ("runs", 81))
        stored = usage.seen_path().read_text()
        self.assertNotIn(CL_TOKEN, stored)
        self.assertNotIn(token_b, stored)

    def test_cli_login_without_verified_launch_identity_does_not_adopt_current_token(self):
        self.login()
        event = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.81}})
        def cli(*args, **kwargs):
            self.assertFalse(kwargs["env"].get("CLAUDE_CODE_OAUTH_TOKEN"))
            self.secrets["claude-oauth-token"] = CL_TOKEN
            kwargs["on_line"](event)
            return mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "review text", "usage": {}}), stderr="")
        with mock.patch.object(pr, "cli_run", side_effect=cli):
            pr.run_claude("p", "s", "sonnet", "low", None)
        self.assertEqual(usage.seen_windows(), {})
        self.assertFalse(usage.seen_path().exists())

    def test_each_run_window_says_when_it_was_reported_and_one_without_a_reset_time_goes_stale(self):
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.answers[usage.CLAUDE_USAGE_URL] = http_error(403)
        now = int(time.time())
        usage.observe({"status": "allowed", "rateLimitType": "seven_day", "utilization": 0.2, "resetsAt": now + 86400}, now=now - 7200, account=usage.claude_account())
        usage.observe({"status": "allowed", "rateLimitType": "five_hour", "utilization": 0.9, "resetsAt": now + 3600}, now=now - 30, account=usage.claude_account())
        usage.observe({"status": "allowed", "rateLimitType": "seven_day_opus", "utilization": 0.5}, now=now - 7200, account=usage.claude_account())
        usage.observe({"status": "allowed", "rateLimitType": "seven_day_sonnet", "utilization": 0.4}, now=now - 60, account=usage.claude_account())
        cl = self.route()["Claude"]
        windows = {w["id"]: w for w in cl["windows"]}
        self.assertEqual(sorted(windows), ["five_hour", "seven_day", "seven_day_sonnet"])
        self.assertEqual((windows["seven_day"]["seen_at"], windows["five_hour"]["seen_at"], windows["seven_day_sonnet"]["seen_at"]), (now - 7200, now - 30, now - 60))
        self.assertEqual(cl["seen_at"], now - 30)

    def test_a_cached_reading_is_dropped_when_the_opencode_key_changes(self):
        self.secrets["opencode-api-key"] = OC_KEY
        self.answers[usage.OPENCODE_USAGE_URL] = OPENCODE
        count = lambda: sum(1 for c in self.calls if c[0] == usage.OPENCODE_USAGE_URL)
        self.route()
        self.route()
        self.assertEqual(count(), 1)
        self.secrets["opencode-api-key"] = "oc_sk_" + "w" * 20
        self.route()
        self.assertEqual(count(), 2)

    def test_a_token_refresh_for_the_same_login_keeps_its_runs_and_another_account_does_not(self):
        claude_json = self.home / ".claude.json"
        claude_json.write_text(json.dumps({"oauthAccount": {"accountUuid": "acct-1"}}))
        self.login()
        self.answers[usage.CLAUDE_USAGE_URL] = http_error(403)
        self.seen_five_hour()
        self.assertEqual([w["id"] for w in self.route()["Claude"]["windows"]], ["five_hour"])
        usage.CACHE.clear()
        self.login(accessToken="refreshed-token-" + "q" * 20, refreshToken="r2" * 15)
        self.assertEqual([w["id"] for w in self.route()["Claude"]["windows"]], ["five_hour"])
        claude_json.write_text(json.dumps({"oauthAccount": {"accountUuid": "acct-2"}}))
        other = self.route()["Claude"]
        self.assertEqual((other["ok"], other["windows"]), (False, []))

    def test_unknown_login_cannot_reuse_another_unknown_logins_reading_or_runs(self):
        self.login(accessToken="first-token", refreshToken="first-refresh")
        self.assertIsNone(usage.claude_account())
        self.seen_five_hour()
        self.answers[usage.CLAUDE_USAGE_URL] = CLAUDE
        self.assertTrue(self.route()["Claude"]["ok"])
        self.assertTrue(self.route()["Claude"]["ok"])
        self.assertEqual(sum(1 for url, _ in self.calls if url == usage.CLAUDE_USAGE_URL), 1)
        self.login(accessToken="second-token", refreshToken="second-refresh")
        self.answers[usage.CLAUDE_USAGE_URL] = http_error(403)
        second = self.route()["Claude"]
        self.assertEqual((second["ok"], second["windows"]), (False, []))
        self.assertEqual(sum(1 for url, _ in self.calls if url == usage.CLAUDE_USAGE_URL), 2)

    def test_runs_recorded_before_accounts_were_tracked_are_not_trusted(self):
        self.secrets["claude-oauth-token"] = CL_TOKEN
        self.answers[usage.CLAUDE_USAGE_URL] = http_error(403)
        (self.tmp / "data").mkdir()
        (self.tmp / "data" / "usage-seen.json").write_text(json.dumps({"five_hour": {"used_percent": 50, "resets_at": None, "status": "allowed", "at": 1}}))
        self.assertEqual(self.route()["Claude"]["windows"], [])

    def test_helpers(self):
        self.assertIsNone(usage.percent(True))
        self.assertIsNone(usage.percent(float("nan")))
        self.assertEqual(usage.percent(150), 100)
        self.assertEqual(usage.instant(1764104400000), 1764104400)
        self.assertIsNone(usage.instant(12))
        self.assertIsNone(usage.instant("soon"))
        usage.observe(None)
        usage.observe({"rateLimitType": "  "})
        self.assertEqual(usage.seen_windows(), {})


class SendsAUserAgent(Base):
    def test_usage_reads_name_themselves_because_cloudflare_refuses_the_python_default(self):
        seen = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return b"{}"
        with mock.patch.object(usage.urllib.request, "urlopen", lambda req, timeout=0: seen.append(req.get_header("User-agent")) or Resp()):
            usage.get_json("https://example.invalid/usage", {"Authorization": "Bearer k"})
        self.assertEqual(seen, ["pr-review-dashboard"])


class Causes(Base):
    def test_claude_tokens_by_cause_model_and_kind_of_run(self):
        import time as _t

        def step(name, who, tokens):
            return {"name": name, "who": who, "tokens": tokens}

        def save(sha, model, started, steps):
            pr.save_review("o/a", 7, sha * 40, model, {"state": "done", "model": model, "started": started, "progress": {"steps": steps}})
        now = _t.time()
        save("a", "sonnet", now - 300, [step("Review by Sonnet 5.5", "sonnet", 100), step("Second check by Sonnet 5.5", "sonnet", 40), step("Posting comments", None, 0)])
        save("b", "sonnet", now - 200, [step("Review by Sonnet 5.5", "sonnet", 70), step("Checking open findings", "oc_x", 999), step("Claude confirms the proposed fixes", "opus", 5)])
        save("c", "sonnet", now - 9 * 86400, [step("Review by Sonnet 5.5", "sonnet", 1000)])
        with mock.patch.dict(pr.OPENCODE_MODELS, {"oc_x": "x"}):
            status, body = usage.causes_route("days=7")
        self.assertEqual(status, 200)
        self.assertEqual((body["reviews"], body["claude_tokens"]), (2, 215))
        self.assertEqual(body["by_cause"], {"review": 170, "second check": 40, "fix check": 5})
        self.assertEqual(body["by_kind"], {"first review": 140, "review of a new commit": 75})
