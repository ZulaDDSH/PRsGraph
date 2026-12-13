"""The error log behind the dashboard's Logs page: what it records, that it never keeps a secret, how long it keeps entries, and the page's API."""
import base64
import http.client
import io
import json
import os
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ.setdefault("REPOS", "o/a,o/b")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pr-review-test-"))

import errorlog
import pr_review as pr

SHA = "a" * 40
# Built at run time so the repository's own secret scan (tools/ci/checks.py) does not flag this file.
GH_TOKEN = "gh" + "p_" + "Q7w" * 12
PAT = "github" + "_pat_" + "11ABCD" * 8
ANT = "sk-" + "ant-" + "oat01-" + "Zx9" * 10
OC_KEY = "oc" + "_sk_" + "live" * 6
PROXY = "proxy-shared-secret-" + "9" * 12
STORED = {"github-token": GH_TOKEN, "claude-oauth-token": ANT, "proxy-secret": PROXY, "opencode-api-key": OC_KEY}
ALL = (GH_TOKEN, PAT, ANT, OC_KEY, PROXY)


def entries(**kw):
    return errorlog.read(**kw)["entries"]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patcher in (mock.patch.object(pr, "DATA", Path(tmp.name)), mock.patch.object(pr, "read_secret", lambda name: STORED.get(name, "")),
                        mock.patch.dict(os.environ, {"OPENCODE_API_KEY": ""})):
            patcher.start()
            self.addCleanup(patcher.stop)
        errorlog.LAST.clear()
        errorlog.STATE.update(lines=None, file=None)

    def raw(self):
        return errorlog.path().read_text(encoding="utf-8") if errorlog.path().exists() else ""


class NoSecrets(Base):
    def test_webhook_secret_is_scrubbed_from_logs_api_and_rejected_in_model_output(self):
        self.check_webhook_secret("synthetic webhook value " + "Q" * 17)

    def test_invalid_short_webhook_value_does_not_reject_or_corrupt_incidental_text(self):
        with mock.patch.object(pr, "read_secret", side_effect=lambda name: "a" if name == "github-webhook-secret" else ""), \
                mock.patch.dict(os.environ, {"HOME": str(pr.DATA)}):
            text = "A normal answer about a variable."
            self.assertNotIn("a", pr.secret_values())
            self.assertFalse(pr.leaks_secret(text))
            self.assertEqual(errorlog.scrub(text), text)
            result = mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": text}), stderr="")
            with mock.patch.object(pr, "cli_run", return_value=result):
                self.assertEqual(pr.run_claude("prompt", "system", "sonnet", "low", None), text)

    def check_webhook_secret(self, secret):
        out = io.StringIO()
        with mock.patch.object(pr, "read_secret", side_effect=lambda name: secret if name == "github-webhook-secret" else ""), \
                mock.patch.dict(os.environ, {"HOME": str(pr.DATA)}), mock.patch("sys.stdout", out):
            self.assertIn(secret, pr.secret_values())
            self.assertTrue(pr.leaks_secret("The response included " + secret))
            errorlog.report("webhook", "Delivery failed " + secret, RuntimeError("details " + secret))
            for text in (self.raw(), out.getvalue(), json.dumps(errorlog.get_route("")[1]),
                         json.dumps(pr.scrub_error_fields({"error": secret, "post_error": secret}))):
                self.assertNotIn(secret, text)
                self.assertIn("[removed]", text)
            result = mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "Answer " + secret}), stderr="")
            with mock.patch.object(pr, "cli_run", return_value=result), self.assertRaisesRegex(RuntimeError, "review discarded"):
                pr.run_claude("prompt", "system", "sonnet", "low", None)

    def test_mcp_credentials_from_files_and_environment_are_scrubbed(self):
        files = {"linear-api-key": "linear_file_12345", "anthropic-api-key": "anthropic_file_12345"}
        env = {"LINEAR_API_KEY": "linear_env_12345", "ANTHROPIC_API_KEY": "anthropic_env_12345"}
        secrets = list(files.values()) + list(env.values())
        with mock.patch.object(pr, "read_secret", side_effect=lambda name: files.get(name, "")), mock.patch.dict(os.environ, env):
            errorlog.report("review", " ".join(secrets), RuntimeError(" ".join(secrets)))
            for value in secrets:
                self.assertNotIn(value, self.raw())
                self.assertNotIn(value, json.dumps(errorlog.get_route("")[1]))

    def test_unconfigured_linear_token_pattern_is_scrubbed(self):
        token = "lin_api_" + "unconfigured_1234567890"
        self.assertTrue(pr.leaks_secret("auth failed for " + token))
        errorlog.report("review", "Linear failed with " + token, RuntimeError("detail " + token))
        for text in (self.raw(), json.dumps(errorlog.get_route("")[1]), json.dumps(pr.scrub_error_fields({"error": token}))):
            self.assertNotIn(token, text)
            self.assertIn("[removed]", text)

    def test_the_worker_secret_and_split_escaped_or_encoded_values_are_flagged(self):
        worker = "worker-made-up-value-0123456789"
        stored = dict(STORED, **{"worker-secret": worker})
        escaped = "".join(chr(92) + f"u{ord(c):04x}" for c in PROXY)
        encoded = base64.b64encode((PROXY + "tail").encode()).decode()
        with mock.patch.object(pr, "read_secret", lambda name: stored.get(name, "")), mock.patch.dict(os.environ, {"HOME": str(pr.DATA)}):
            for text in (worker, PROXY[:10] + chr(10) + "  " + PROXY[10:], '{"body": "' + escaped + '"}', encoded):
                self.assertTrue(pr.leaks_secret("answer " + text), text)
            self.assertFalse(pr.leaks_secret("The ghp_ prefix and a worker made up value are only prose: C:" + chr(92) + "users" + chr(92) + "u12"))

    def test_a_value_encoded_at_any_offset_or_split_by_unseen_characters_is_flagged(self):
        worker = "made??>>~~up??>>~~value??>>~~0123"
        self.assertNotEqual(base64.b64encode(worker.encode()), base64.urlsafe_b64encode(worker.encode()))
        texts = [encode((lead + worker + tail).encode()).decode() for encode in (base64.b64encode, base64.urlsafe_b64encode)
                 for lead in ("", "a", "ab", "abc") for tail in ("", "z", "zz", "tail")]
        token = "gh" + "p_" + "Ab12" * 9
        texts += [value[:9] + mark + value[9:] for value in (worker, token) for mark in map(chr, (0x200B, 0x200D, 0x2060, 0xFEFF, 0xAD, 0x34F, 0xFE0F, 0xE0041))]
        texts.append(token[:9] + chr(92) + "u200b" + token[9:])
        with mock.patch.object(pr, "read_secret", lambda name: worker if name == "worker-secret" else ""), mock.patch.dict(os.environ, {"HOME": str(pr.DATA)}):
            for text in texts:
                self.assertTrue(pr.leaks_secret("answer " + text), ascii(text))
            self.assertFalse(pr.leaks_secret("ordinary prose " + base64.b64encode(b"nothing secret here at all").decode()))

    def test_server_issued_token_shapes_are_flagged_and_scrubbed(self):
        for token in ("pr" + "r_" + "Ab3-" * 10 + "xyz", "lin" + "_oauth_" + "1234567890abcdef"):
            self.assertTrue(pr.leaks_secret("auth " + token), token)
            self.assertNotIn(token, errorlog.scrub("auth " + token + " failed", []))
        self.assertFalse(pr.leaks_secret("review node PRR_kwDOAbCdEf4AbCdE and the prr_ prefix"))

    def test_no_secret_is_stored_printed_or_served(self):
        """A key in the message, in the stack trace and in request data is removed before anything reaches the disk, stdout or the page."""
        request = {"Authorization": "Bearer " + GH_TOKEN, "env": {"ANTHROPIC_AUTH_TOKEN": OC_KEY, "CLAUDE_CODE_OAUTH_TOKEN": ANT}, "url": f"https://x:{PROXY}@h/p"}

        def call_api():
            payload = json.dumps(request)
            raise RuntimeError(f"GitHub said no to {PAT} with payload {payload} and key={OC_KEY}")
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            try:
                call_api()
            except RuntimeError as exc:
                errorlog.report("review", f"Review failed for {GH_TOKEN}", exc, repo="o/a", number=3, sha=SHA, model="oc_kimi")
        stored, printed = self.raw(), out.getvalue()
        served = json.dumps(errorlog.get_route("")[1])
        self.assertIn("call_api", stored, "the stack trace should be kept")
        self.assertIn("[removed]", stored)
        for text in (stored, printed, served):
            for secret in ALL:
                self.assertNotIn(secret, text)
            for prefix in ("ghp_", "github_pat_", "sk-ant-", "oc_sk_"):
                self.assertNotIn(prefix, text)
        entry = entries()[0]
        self.assertEqual((entry["repo"], entry["number"], entry["model"], entry["source"]), ("o/a", 3, "oc_kimi", "review"))

    def test_scrub_shapes(self):
        cases = {
            "Authorization: token " + GH_TOKEN: "Authorization: [removed]",
            "GIT_CONFIG_VALUE_0=Authorization: basic eC1hY2Nlc3MtdG9rZW46c2VjcmV0MTIz": "GIT_CONFIG_VALUE_0=Authorization: [removed]",
            "fetch https://x-access-token:abc123def@github.com/o/a.git": "fetch https://[removed]@github.com/o/a.git",
            "GET /api?access_token=abc123&page=2": "GET /api?access_token=[removed]&page=2",
            'password = "hunter22"': "password = [removed]",
            "-----" + "BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----" + "END RSA PRIVATE KEY-----": "[removed]",
        }
        for raw, want in cases.items():
            self.assertEqual(errorlog.scrub(raw, []), want)
        # Ordinary messages stay readable.
        for text in ("GitHub token is not set on the server", "OpenCode API key is not set on the server (secrets/opencode-api-key)", "author: alice",
                     "max_tokens: 4000", "HTTP Error 403: Forbidden", "basic information missing"):
            self.assertEqual(errorlog.scrub(text, []), text)

    def test_stored_secret_values_are_removed_even_without_a_known_shape(self):
        odd = "plainlookingvalue" + "42" * 6
        with mock.patch.object(pr, "read_secret", lambda name: odd if name == "proxy-secret" else ""):
            errorlog.report("server", "Proxy check failed", RuntimeError("sent " + odd))
            self.assertNotIn(odd, self.raw())

    def test_github_error_body_is_kept_and_scrubbed(self):
        body = io.BytesIO(json.dumps({"message": "Resource not accessible by integration " + GH_TOKEN}).encode())
        exc = urllib.error.HTTPError("https://api.github.com/x", 403, "Forbidden", {}, body)
        errorlog.report("github", "Posting a status failed", exc, repo="o/a", number=1)
        msg = entries()[0]["message"]
        self.assertIn("HTTP Error 403", msg)
        self.assertIn("Resource not accessible by integration", msg)
        self.assertNotIn(GH_TOKEN, msg)

    def test_reviewer_cannot_read_the_log(self):
        self.assertIn("Read(//work/logs/**)", pr.CLAUDE_SETTINGS)


class Storage(Base):
    def test_survives_a_restart(self):
        errorlog.report("learning", "Export failed", ValueError("disk full"), repo="o/b")
        errorlog.LAST.clear()
        errorlog.STATE.update(lines=None, file=None)  # a new process
        got = entries()
        self.assertEqual([(e["source"], e["what"], e["message"], e["repo"]) for e in got], [("learning", "Export failed", "disk full", "o/b")])

    def test_retention_keeps_the_newest_entries_of_the_last_days(self):
        old = time.time() - (errorlog.MAX_DAYS + 1) * 86400
        errorlog.path().parent.mkdir(parents=True)
        errorlog.path().write_text(json.dumps({"id": "old1", "at": old, "source": "server", "what": "Old", "message": ""}) + "\n")
        with mock.patch.object(errorlog, "MAX_ENTRIES", 5), mock.patch.object(errorlog, "SLACK", 3):
            for i in range(12):
                errorlog.report("server", f"Error {i}", RuntimeError(str(i)))
            lines = self.raw().splitlines()
            self.assertLessEqual(len(lines), 5 + 3)
            got = [e["what"] for e in entries(limit=50)]
        self.assertEqual(got[0], "Error 11")
        self.assertNotIn("Old", got)
        self.assertNotIn("Error 0", got)

    def test_a_burst_of_distinct_errors_keeps_the_repeat_state_bounded_and_the_newest_repeats(self):
        with mock.patch.object(errorlog, "MAX_ENTRIES", 5):
            for i in range(50):
                errorlog.report("server", f"Error {i}", RuntimeError(str(i)))
            self.assertEqual(len(errorlog.LAST), 5)
            before = len(self.raw().splitlines())
            errorlog.report("server", "Error 49", RuntimeError("49"))
            self.assertEqual(len(self.raw().splitlines()), before + 1)
            self.assertIn("repeat_of", self.raw().splitlines()[-1])
            errorlog.report("server", "Error 0", RuntimeError("0"))
            self.assertNotIn("repeat_of", self.raw().splitlines()[-1])

    def test_a_repeating_error_is_counted_not_repeated(self):
        for _ in range(4):
            errorlog.report("automation", "Merge-block check failed", urllib.error.URLError("down"))
        got = entries()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["repeats"], 3)
        with mock.patch.object(errorlog.time, "time", lambda: time.monotonic() + 10 ** 10):
            errorlog.report("automation", "Merge-block check failed", urllib.error.URLError("down"))
        self.assertEqual(len(errorlog.load()), 2)

    def test_logging_never_raises(self):
        with mock.patch.object(errorlog, "append", side_effect=OSError("read-only")), mock.patch("sys.stdout", io.StringIO()) as out:
            errorlog.report("server", "x", RuntimeError("y"))
        self.assertIn("error log failed", out.getvalue())

    def test_job_key_fills_the_context(self):
        errorlog.report("review", "Command failed", RuntimeError("x"), key=("o/a", 9, SHA, "ask", "sonnet"))
        e = entries()[0]
        self.assertEqual((e["repo"], e["number"], e["sha"], e["model"]), ("o/a", 9, SHA, "ask/sonnet"))


class Reading(Base):
    def setUp(self):
        super().setUp()
        now = time.time()
        rows = [("review", "Review failed", "rate limited", "o/a", 1, now - 30), ("github", "Posting failed", "HTTP Error 403", "o/b", 2, now - 7200),
                ("server", "GET /x failed", "KeyError: 'k'", None, None, now - 3 * 86400)]
        errorlog.path().parent.mkdir(parents=True)
        errorlog.path().write_text("".join(json.dumps({"id": f"e{i}", "at": at, "source": s, "what": w, "message": m, "repo": r, "number": n})
                                           + "\n" for i, (s, w, m, r, n, at) in enumerate(rows)))

    def test_newest_first_with_counts(self):
        out = errorlog.read()
        self.assertEqual([e["id"] for e in out["entries"]], ["e0", "e1", "e2"])
        self.assertEqual((out["counts"]["review"], out["counts"]["github"], out["counts"]["server"], out["total"]), (1, 1, 1, 3))

    def test_filters(self):
        now = time.time()
        self.assertEqual([e["id"] for e in entries(source="github")], ["e1"])
        self.assertEqual([e["id"] for e in entries(since=now - 3600)], ["e0"])
        self.assertEqual([e["id"] for e in entries(q="403")], ["e1"])
        self.assertEqual([e["id"] for e in entries(q="#2")], ["e1"])
        self.assertEqual([e["id"] for e in entries(q="o/a rate")], ["e0"])
        page = errorlog.read(limit=1)
        self.assertEqual(([e["id"] for e in page["entries"]], page["more"]), (["e0"], True))
        self.assertEqual([e["id"] for e in entries(before=page["entries"][0]["at"])], ["e1", "e2"])

    def test_a_repeated_error_sorts_and_pages_by_its_latest_occurrence(self):
        now = time.time()
        lines = [{"id": "r1", "at": now - 900, "source": "review", "what": "Repeats", "message": "again"},
                 {"repeat_of": "r1", "at": now - 5, "n": 1}]
        lines += [{"id": f"n{i}", "at": now - 600 + i, "source": "review", "what": f"Once {i}", "message": "x"} for i in range(3)]
        with open(errorlog.path(), "a", encoding="utf-8") as f:
            f.write("".join(json.dumps(x) + "\n" for x in lines))
        got = entries()
        self.assertEqual([e["id"] for e in got], ["r1", "e0", "n2", "n1", "n0", "e1", "e2"])
        self.assertEqual(errorlog.latest(got[0]), now - 5)
        self.assertEqual([e["id"] for e in entries(since=now - 100)], ["r1", "e0"])
        first = errorlog.read(limit=1)
        self.assertEqual(([e["id"] for e in first["entries"]], first["more"]), (["r1"], True))
        self.assertEqual([e["id"] for e in entries(before=errorlog.latest(first["entries"][0]))], ["e0", "n2", "n1", "n0", "e1", "e2"])
        self.assertEqual([e["id"] for e in entries(before=errorlog.latest(got[1]), limit=2)], ["n2", "n1"])

    def test_route_validates(self):
        self.assertEqual(errorlog.get_route("source=nope")[0], 400)
        self.assertEqual(errorlog.get_route("since=abc")[0], 400)
        self.assertEqual(errorlog.get_route("limit=-3")[0], 400)
        code, out = errorlog.get_route("source=review&limit=9999")
        self.assertEqual((code, [e["id"] for e in out["entries"]]), (200, ["e0"]))


class Resolving(Base):
    """Marking an error or warning resolved: shared on the server, hides every entry of that kind, and shows it again if it comes back."""

    def report(self, what="Posting failed", message="HTTP Error 403", **kw):
        return errorlog.record(kw.pop("source", "github"), what, message=message, repo="o/a", number=1, **kw)

    def test_resolved_entries_leave_the_open_list(self):
        a, b = self.report(), self.report("Review failed", "rate limited", source="review")
        out = errorlog.resolve(a, "nomad")
        self.assertEqual((out["status"], out["entries"]), ("resolved", 1))
        self.assertEqual([e["id"] for e in entries()], [b])
        done = entries(status="resolved")
        self.assertEqual([(e["id"], e["status"], e["resolved_by"], e["reopened"]) for e in done], [(a, "resolved", "nomad", False)])
        self.assertEqual({e["id"] for e in entries(status="all")}, {a, b})
        page = errorlog.read()
        self.assertEqual((page["counts"]["github"], page["counts"]["review"], page["total"]), (0, 1, 1))
        self.assertEqual(page["status_counts"], {"open": 1, "resolved": 1, "all": 2})
        self.assertEqual(errorlog.read(source="github")["status_counts"], {"open": 0, "resolved": 1, "all": 1})

    def test_resolving_one_resolves_every_entry_of_that_kind(self):
        first = self.report()
        errorlog.LAST.clear()  # past the repeat window: a second entry of the same kind, not a repeat
        second = self.report()
        other = self.report(message="HTTP Error 404")
        self.assertNotEqual(first, second)
        self.assertEqual(errorlog.resolve(second, "nomad")["entries"], 2)
        self.assertEqual([e["id"] for e in entries()], [other])

    def test_an_error_that_comes_back_is_open_again(self):
        old = self.report()
        errorlog.resolve(old, "nomad")
        errorlog.LAST.clear()
        later = time.time() + 5
        with mock.patch("time.time", lambda: later):
            new = self.report()
        open_now = entries()
        self.assertEqual([(e["id"], e["reopened"], e["resolved_by"]) for e in open_now], [(new, True, "nomad")])
        self.assertEqual([e["id"] for e in entries(status="resolved")], [old])
        with mock.patch("time.time", lambda: later + 1):
            errorlog.resolve(new, "dev2")
        self.assertEqual(entries(), [])
        self.assertEqual({e["resolved_by"] for e in entries(status="resolved")}, {"dev2"})

    def test_a_repeat_after_resolving_reopens_the_entry(self):
        first = self.report()
        errorlog.resolve(first, "nomad")
        later = time.time() + 5
        with mock.patch("time.time", lambda: later):
            self.assertEqual(self.report(), first)  # within the repeat window: folded into the same entry
        e = entries()[0]
        self.assertEqual((e["id"], e["status"], e["reopened"], e["repeats"]), (first, "open", True, 1))

    def test_reopen_undoes_it(self):
        a = self.report()
        errorlog.resolve(a, "nomad")
        self.assertEqual(errorlog.resolve(a, "nomad", reopen=True)["status"], "open")
        e = entries()[0]
        self.assertEqual((e["id"], e["status"], e["reopened"]), (a, "open", False))
        self.assertNotIn("resolved_by", e)

    def test_kept_on_the_server_across_a_restart(self):
        a = self.report()
        errorlog.resolve(a, "nomad")
        errorlog.LAST.clear()
        errorlog.STATE.update(lines=None, file=None)
        self.assertTrue(errorlog.marks_path().exists())
        self.assertEqual(entries(), [])
        errorlog.marks_path().write_text("not json")
        self.assertEqual([e["id"] for e in entries()], [a])

    def test_warnings_are_kept_apart_from_errors(self):
        errorlog.warn("check", "Second check failed", RuntimeError("empty result"), repo="o/a")
        e = entries()[0]
        self.assertEqual((e["level"], e["source"], e["what"]), ("warning", "check", "Second check failed"))
        errorlog.resolve(e["id"], "nomad")
        self.assertEqual(entries(), [])
        err = errorlog.record("check", "Second check failed", RuntimeError("empty result"), repo="o/a")
        self.assertEqual([(x["id"], x["level"], x["reopened"]) for x in entries()], [(err, "error", False)])

    def test_old_entries_without_a_level_are_errors(self):
        errorlog.path().parent.mkdir(parents=True)
        errorlog.path().write_text(json.dumps({"id": "e0", "at": time.time() - 10, "source": "server", "what": "x", "message": "y"}) + "\n")
        self.assertEqual((entries()[0]["level"], entries()[0]["status"]), ("error", "open"))
        errorlog.resolve("e0", "nomad")
        self.assertEqual(entries(), [])

    def test_compaction_forgets_marks_for_errors_no_longer_in_the_log(self):
        a = self.report()
        errorlog.resolve(a, "nomad")
        with mock.patch.object(errorlog, "MAX_ENTRIES", 2), mock.patch.object(errorlog, "SLACK", 0):
            for i in range(3):
                self.report(message=f"HTTP Error 50{i}")
        self.assertEqual(errorlog.load_marks(), {})

    def test_who_resolved_is_scrubbed(self):
        a = self.report()
        errorlog.resolve(a, GH_TOKEN)
        self.assertNotIn(GH_TOKEN, errorlog.marks_path().read_text())
        self.assertIsNone(errorlog.resolve("nope", "nomad"))

    def test_routes_validate(self):
        a = self.report()
        self.assertEqual(errorlog.get_route("status=nope")[0], 400)
        code, out = errorlog.get_route("status=all")
        self.assertEqual((code, out["status"], [e["id"] for e in out["entries"]]), (200, "all", [a]))
        for body in ({"action": "delete", "id": a}, {"action": "resolve"}, {"action": "resolve", "id": "../x"}, {"action": "resolve", "id": 3}):
            with self.assertRaises(ValueError):
                errorlog.post_route(body)
        self.assertEqual(errorlog.post_route({"action": "resolve", "id": "missing"})[0], 404)
        self.assertEqual(errorlog.post_route({"action": "resolve", "id": a, "_user": "nomad"})[0], 200)

    def test_review_steps_that_failed_while_the_review_went_on_are_warnings(self):
        import grading
        import local_model
        import reviewer
        for module in (grading, local_model, reviewer):
            source = Path(module.__file__).read_text()
            self.assertIn("errorlog.warn(", source, module.__name__)
        self.assertIn('errorlog.warn("review", "Verify pass failed"', Path(reviewer.__file__).read_text())


class Consistency(Base):
    def test_a_repeat_of_an_entry_that_compaction_evicted_is_recorded_again(self):
        with mock.patch.object(errorlog, "MAX_ENTRIES", 3), mock.patch.object(errorlog, "SLACK", 1):
            first = errorlog.record("github", "Posting failed", message="HTTP 403", repo="o/a", number=1)
            for i in range(6):
                errorlog.record("server", f"Other {i}", message=f"m{i}")
            self.assertNotIn(first, [e["id"] for e in entries(limit=50)])
            again = errorlog.record("github", "Posting failed", message="HTTP 403", repo="o/a", number=1)
            self.assertNotEqual(again, first)
            self.assertIn(again, [e["id"] for e in entries(limit=50)])
            self.assertEqual(errorlog.record("github", "Posting failed", message="HTTP 403", repo="o/a", number=1), again)
            self.assertEqual(next(e for e in entries(limit=50) if e["id"] == again)["repeats"], 1)

    def test_a_repeat_of_a_retained_entry_is_still_folded(self):
        with mock.patch.object(errorlog, "MAX_ENTRIES", 3), mock.patch.object(errorlog, "SLACK", 1):
            for i in range(6):
                errorlog.record("server", f"Other {i}", message=f"m{i}")
            kept = errorlog.record("server", "Other 5", message="m5")
            self.assertEqual(len([e for e in entries(limit=50) if e["what"] == "Other 5"]), 1)
            self.assertEqual(kept, next(e["id"] for e in entries(limit=50) if e["what"] == "Other 5"))

    def test_messages_that_share_a_long_prefix_are_not_folded_together(self):
        prefix = "x" * errorlog.MESSAGE_MAX
        first = errorlog.record("server", "Long", message=prefix + "one")
        second = errorlog.record("server", "Long", message="y" * 400 + "two")
        third = errorlog.record("server", "Long", message="y" * 400 + "three")
        self.assertEqual(len({first, second, third}), 3)
        self.assertEqual(errorlog.record("server", "Long", message="y" * 400 + "two"), second)

    def test_messages_that_share_a_long_prefix_are_resolved_separately(self):
        one = errorlog.record("server", "Long", message="x" * 400 + "one")
        two = errorlog.record("server", "Long", message="x" * 400 + "two")
        errorlog.resolve(one, "dev")
        status = {e["id"]: e["status"] for e in entries(status="all")}
        self.assertEqual(status, {one: "resolved", two: "open"})
        self.assertEqual(len({e["fingerprint"] for e in entries(status="all")}), 2)

    def test_a_record_waiting_for_the_lock_is_timestamped_after_a_resolution_that_got_in_first(self):
        clock, waiting = [100.0], threading.Event()
        fake = types.SimpleNamespace(time=lambda: clock[0])
        with mock.patch.object(errorlog, "time", fake):
            first = errorlog.record("server", "Slow", message="m")
            with mock.patch.object(errorlog, "print", lambda *a, **k: waiting.set(), create=True):
                with errorlog.LOCK:
                    late = threading.Thread(target=errorlog.record, args=("server", "Slow"), kwargs={"message": "m"})
                    late.start()
                    self.assertTrue(waiting.wait(10))
                    clock[0] = 150.0
                    errorlog.save_marks({errorlog.fingerprint(errorlog.load()[0]): {"at": 150.0, "by": "dev"}})
                    clock[0] = 200.0
                late.join(10)
            row = next(e for e in errorlog.read(status="all")["entries"] if e["id"] == first)
        self.assertEqual((row["last_at"], row["status"], row["reopened"]), (200.0, "open", True))

    def frozen(self, call, *args, **kw):
        self.now = getattr(self, "now", round(time.time(), 3))
        with mock.patch("time.time", lambda: self.now), mock.patch("sys.stdout", io.StringIO()):
            return call(*args, **kw)

    def failure(self):
        return self.frozen(errorlog.record, "github", "Posting failed", message="HTTP 403", repo="o/a", number=1)

    def row(self, entry_id):
        return next(e for e in errorlog.read(status="all")["entries"] if e["id"] == entry_id)

    def test_a_repeat_in_the_millisecond_of_the_resolution_reopens_the_entry(self):
        first = self.failure()
        self.frozen(errorlog.resolve, first, "dev")
        self.assertEqual(self.failure(), first)
        row = self.row(first)
        self.assertEqual((row["status"], row["reopened"], row["repeats"]), ("open", True, 1))

    def test_a_new_entry_in_the_millisecond_of_the_resolution_is_open(self):
        first = self.failure()
        self.frozen(errorlog.resolve, first, "dev")
        errorlog.LAST.clear()
        again = self.failure()
        self.assertNotEqual(again, first)
        self.assertEqual((self.row(again)["status"], self.row(again)["reopened"]), ("open", True))

    def test_an_error_logged_in_the_millisecond_before_the_resolution_stays_resolved(self):
        first = self.failure()
        self.frozen(errorlog.resolve, first, "dev")
        row = self.row(first)
        self.assertEqual((row["status"], row["reopened"]), ("resolved", False))

    def test_a_bulk_resolution_in_the_millisecond_of_an_occurrence_covers_it_and_not_a_later_one(self):
        first = self.failure()
        self.assertEqual(self.failure(), first)
        self.frozen(errorlog.resolve_batch, [first], "dev")
        self.assertEqual(self.row(first)["status"], "resolved")
        self.assertEqual(self.failure(), first)
        self.assertEqual(self.row(first)["status"], "open")


class Cursor(Base):
    def setUp(self):
        super().setUp()
        self.at = round(time.time() - 60, 3)
        rows = [{"id": f"e{i}", "at": self.at - (10 if i < 2 else 0), "source": "server", "what": f"w{i}", "message": ""} for i in range(7)]
        errorlog.path().parent.mkdir(parents=True)
        errorlog.path().write_text("".join(json.dumps(r) + "\n" for r in rows))

    def pages(self, size):
        got, before, before_id = [], None, None
        while True:
            page = errorlog.read(limit=size, before=before, before_id=before_id)
            got.append([e["id"] for e in page["entries"]])
            if not page["more"]:
                return got
            last = page["entries"][-1]
            before, before_id = last["at"], last["id"]

    def test_entries_sharing_the_boundary_timestamp_appear_on_the_next_page(self):
        pages = self.pages(3)
        self.assertEqual([i for page in pages for i in page], ["e6", "e5", "e4", "e3", "e2", "e1", "e0"])
        self.assertEqual(len(pages), 3)

    def test_the_route_takes_the_cursor_and_rejects_a_bad_one(self):
        code, out = errorlog.get_route("limit=3")
        last = out["entries"][-1]
        code, out = errorlog.get_route(f"limit=3&before={last['at']}&before_id={last['id']}")
        self.assertEqual((code, [e["id"] for e in out["entries"]]), (200, ["e3", "e2", "e1"]))
        self.assertEqual(errorlog.get_route("before=5&before_id=a/b")[0], 400)

    def test_a_cursor_whose_entry_is_gone_falls_back_to_older_timestamps(self):
        out = errorlog.read(before=self.at, before_id="gone")
        self.assertEqual([e["id"] for e in out["entries"]], ["e1", "e0"])


class Hooks(Base):
    def test_webhook_secret_is_removed_by_main_and_thread_exception_hooks(self):
        self.check_webhook_exception_hooks("synthetic-hook-value-" + "W" * 17)

    def check_webhook_exception_hooks(self, secret):
        old = (errorlog.sys.excepthook, threading.excepthook)
        self.addCleanup(lambda: (setattr(errorlog.sys, "excepthook", old[0]), setattr(threading, "excepthook", old[1])))
        errorlog.install()
        err, out = io.StringIO(), io.StringIO()
        with mock.patch.object(pr, "read_secret", side_effect=lambda name: secret if name == "github-webhook-secret" else ""), \
                mock.patch.dict(os.environ, {"HOME": str(pr.DATA)}), mock.patch("sys.stderr", err), mock.patch("sys.stdout", out):
            errorlog.sys.excepthook(RuntimeError, RuntimeError("main " + secret), None)
            threading.excepthook(types.SimpleNamespace(exc_type=RuntimeError, exc_value=RuntimeError("thread " + secret),
                                                       exc_traceback=None, thread=threading.current_thread()))
        for text in (self.raw(), err.getvalue(), out.getvalue()):
            self.assertNotIn(secret, text)
            self.assertIn("[removed]", text)

    def setUp(self):
        super().setUp()
        pr.update_settings({"comment_style": "separate"})

    def test_unhandled_thread_error_is_recorded(self):
        old = (errorlog.sys.excepthook, threading.excepthook)
        self.addCleanup(lambda: (setattr(errorlog.sys, "excepthook", old[0]), setattr(threading, "excepthook", old[1])))
        errorlog.install()
        with mock.patch("sys.stderr", io.StringIO()):
            t = threading.Thread(target=lambda: 1 / 0, name="outcomes")
            t.start()
            t.join()
        e = entries()[0]
        self.assertEqual((e["source"], e["what"]), ("server", "Unhandled error in outcomes"))
        self.assertIn("ZeroDivisionError", e["trace"])

    def test_unhandled_errors_are_printed_without_secrets_by_both_hooks(self):
        old = (errorlog.sys.excepthook, threading.excepthook)
        self.addCleanup(lambda: (setattr(errorlog.sys, "excepthook", old[0]), setattr(threading, "excepthook", old[1])))
        errorlog.install()
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            t = threading.Thread(target=lambda: (_ for _ in ()).throw(RuntimeError("bad key " + OC_KEY + " and " + PAT)), name="outcomes")
            t.start()
            t.join()
            try:
                raise ValueError("main failed with " + OC_KEY)
            except ValueError as exc:
                errorlog.sys.excepthook(type(exc), exc, exc.__traceback__)
        text = err.getvalue()
        self.assertIn("RuntimeError", text)
        self.assertIn("ValueError", text)
        for secret in (OC_KEY, PAT):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, self.raw())
        self.assertEqual(text.count("ValueError: main failed"), 1)

    def test_mcp_credentials_are_scrubbed_by_both_exception_hooks(self):
        old = (errorlog.sys.excepthook, threading.excepthook)
        self.addCleanup(lambda: (setattr(errorlog.sys, "excepthook", old[0]), setattr(threading, "excepthook", old[1])))
        files = {"linear-api-key": "linear_file_12345", "anthropic-api-key": "anthropic_file_12345"}
        env = {"LINEAR_API_KEY": "linear_env_12345", "ANTHROPIC_API_KEY": "anthropic_env_12345"}
        secrets = list(files.values()) + list(env.values())
        errorlog.install()
        err = io.StringIO()
        with mock.patch.object(pr, "read_secret", side_effect=lambda name: files.get(name, "")), mock.patch.dict(os.environ, env), mock.patch("sys.stderr", err):
            t = threading.Thread(target=lambda: (_ for _ in ()).throw(RuntimeError(" ".join(secrets))))
            t.start()
            t.join()
            try:
                raise ValueError(" ".join(secrets))
            except ValueError as exc:
                errorlog.sys.excepthook(type(exc), exc, exc.__traceback__)
            for value in secrets:
                self.assertNotIn(value, err.getvalue())
                self.assertNotIn(value, self.raw())

    def test_failed_review_is_recorded(self):
        def boom(*a):
            raise RuntimeError("API Error: 401 invalid x-api-key " + OC_KEY)
        with mock.patch.object(pr, "run_job", boom), mock.patch.object(pr, "save_review", lambda *a: None):
            pr.process_job(("o/a", 4, SHA, "oc_kimi", "medium"))
        e = entries()[0]
        self.assertEqual((e["source"], e["what"], e["repo"], e["number"], e["model"]), ("review", "Review failed", "o/a", 4, "oc_kimi"))
        self.assertNotIn(OC_KEY, self.raw())

    def test_failed_auto_post_is_recorded_as_github(self):
        def post(*a):
            raise urllib.error.URLError("timed out")
        with mock.patch.object(pr, "run_job", lambda *a: None), mock.patch.object(pr, "post_review", post), \
                mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_post=True)):
            pr.process_job(("o/a", 5, SHA, "sonnet", "low"))
        e = entries()[0]
        self.assertEqual((e["source"], e["what"], e["number"]), ("github", "Posting the review comment failed", 5))


class Http(Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "REPOS", ["o/a"]),):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, headers=None):
        base = {"X-Review-Proxy": PROXY, "X-Auth-Request-Preferred-Username": "nomad", "X-Requested-With": "pr-review"}
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request(method, path, json.dumps(body) if body is not None else None, dict(base, **(headers or {})))
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_logs_endpoint_needs_the_proxy_and_hides_secrets(self):
        errorlog.report("github", "Posting failed", RuntimeError("bad credentials " + GH_TOKEN), repo="o/a", number=1)
        self.assertEqual(self.call("GET", "/review/api/logs", headers={"X-Review-Proxy": "nope"})[0], 403)
        code, out = self.call("GET", "/review/api/logs?source=github")
        self.assertEqual(code, 200)
        self.assertEqual(out["entries"][0]["message"], "bad credentials [removed]")
        self.assertNotIn(GH_TOKEN, json.dumps(out))

    def test_an_unhandled_route_error_is_a_500_and_recorded(self):
        def broken(query):
            raise KeyError("finished")
        with mock.patch.dict(pr.GET_ROUTES, {"/review/api/broken": broken}), mock.patch("sys.stdout", io.StringIO()):
            code, out = self.call("GET", "/review/api/broken")
        self.assertEqual(code, 500)
        self.assertIn("Logs", out["error"])
        e = entries()[0]
        self.assertEqual((e["source"], e["what"]), ("server", "GET /review/api/broken failed"))
        self.assertIn("KeyError", e["trace"])

    def test_github_failure_on_a_post_is_recorded(self):
        def post(body):
            raise urllib.error.URLError("connection reset")
        with mock.patch.dict(pr.POST_ROUTES, {"/review/api/post": post}), mock.patch("sys.stdout", io.StringIO()):
            code, _ = self.call("POST", "/review/api/post", {"repo": "o/a", "number": 2})
        self.assertEqual(code, 502)
        e = entries()[0]
        self.assertEqual((e["source"], e["repo"], e["number"]), ("github", "o/a", 2))

    def test_any_developer_can_resolve_and_the_sign_in_says_who(self):
        a = errorlog.record("github", "Posting failed", message="HTTP Error 403", repo="o/a", number=1)
        with mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}), mock.patch("sys.stdout", io.StringIO()):
            code, out = self.call("POST", "/review/api/logs", {"action": "resolve", "id": a, "_user": "someone-else", "by": "x"})
            self.assertEqual((code, out["status"], out["entries"]), (200, "resolved", 1))
            code, out = self.call("GET", "/review/api/logs?status=resolved")
            self.assertEqual((code, out["entries"][0]["resolved_by"]), (200, "nomad"))  # the signed-in login, not the body
            self.assertEqual(self.call("POST", "/review/api/logs", {"action": "resolve", "id": a}, {"X-Requested-With": ""})[0], 400)
            self.assertEqual(self.call("POST", "/review/api/logs", {"action": "reopen", "id": "gone"})[0], 404)

    def test_bulk_resolve_updates_only_selected_fingerprints(self):
        with mock.patch("sys.stdout", io.StringIO()):
            a = errorlog.record("github", "Posting failed", message="HTTP Error 403", repo="o/a", number=1)
            errorlog.LAST.clear()
            same = errorlog.record("github", "Posting failed", message="HTTP Error 403", repo="o/a", number=1)
            b = errorlog.record("review", "Review failed", message="timeout", repo="o/a", number=1)
            other = errorlog.record("server", "Restart failed", message="exit", repo="o/a")
            body = {"action": "resolve_batch", "ids": [a, same, a, b, "gone"], "_user": "imposter"}
            self.assertEqual(self.call("POST", "/review/api/logs", {"action": "resolve_batch", "ids": [a, None]})[0], 400)
            self.assertEqual(len(self.call("GET", "/review/api/logs?status=open")[1]["entries"]), 4)
            self.assertEqual(self.call("POST", "/review/api/logs", body),
                             (200, {"resolved": 2, "missing": 1, "unchanged": 0}))
            self.assertEqual([e["id"] for e in self.call("GET", "/review/api/logs?status=open")[1]["entries"]], [other])
            _, resolved = self.call("GET", "/review/api/logs?status=resolved")
            self.assertEqual({e["id"] for e in resolved["entries"]}, {a, same, b})
            self.assertEqual({e["resolved_by"] for e in resolved["entries"]}, {"nomad"})
            self.assertEqual(self.call("POST", "/review/api/logs", body),
                             (200, {"resolved": 0, "missing": 1, "unchanged": 3}))

    def test_bulk_resolve_accepts_more_than_the_default_body_limit(self):
        ids = [f"{i:012d}" for i in range(600)]
        with mock.patch("sys.stdout", io.StringIO()):
            code, out = self.call("POST", "/review/api/logs", {"action": "resolve_batch", "ids": ids})
        self.assertEqual((code, out["missing"]), (200, len(ids)))


if __name__ == "__main__":
    unittest.main()
