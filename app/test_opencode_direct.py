import contextlib
import io
import json
import threading
import time
import unittest
import urllib.error
from unittest import mock

import pr_review as pr
import opencode_direct as direct
import progress

KEY = "oc_sk_TESTKEY1234567890"
MODELS = {"oc_ds": "deepseek-v4.1-flash"}


def sse(text="A review", usage=None, stop="end_turn", chunks=None, thinking="", end=True, first=None):
    def line(kind, **data):
        return b"event: " + kind.encode() + b"\ndata: " + json.dumps(dict(data, type=kind)).encode() + b"\n\n"
    out = [line("message_start", message={"id": "m", "usage": first or {"input_tokens": 120, "output_tokens": 1}})]
    out.append(line("content_block_start", index=0, content_block={"type": "text", "text": ""}))
    if thinking:
        out.append(line("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": thinking, "text": thinking}))
    for piece in chunks or ([text] if text else []):
        out.append(line("content_block_delta", index=0, delta={"type": "text_delta", "text": piece}))
    out.append(line("message_delta", delta={"stop_reason": stop}, usage=usage or {"output_tokens": 30}))
    if end:
        out.append(line("message_stop"))
    return b"".join(out).splitlines(keepends=True)


class FakeResponse:
    def __init__(self, lines):
        self.lines, self.fp, self.closed = list(lines), mock.Mock(), False

    def readline(self, limit=-1):
        return self.lines.pop(0) if self.lines else b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True


class Wire:
    """Patches the one network boundary, opencode_direct.open_stream, and keeps every request it was asked to send."""
    def __init__(self, lines=None, error=None):
        self.lines, self.error, self.requests, self.timeouts, self.response = lines, error, [], [], None

    def __call__(self, req, timeout):
        self.requests.append(req)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        self.response = FakeResponse(self.lines if self.lines is not None else sse())
        return self.response

    def body(self, index=-1):
        return json.loads(self.requests[index].data)

    def header(self, name, index=-1):
        return {k.lower(): v for k, v in self.requests[index].header_items()}.get(name.lower())


@contextlib.contextmanager
def opencode(wire, key=KEY):
    with mock.patch.object(direct, "open_stream", wire), mock.patch.object(pr, "OPENCODE_MODELS", dict(MODELS)), mock.patch.object(pr, "opencode_key", lambda: key), \
            mock.patch.object(pr, "secret_values", lambda: [key]):
        yield wire


def http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError("https://opencode.test/anthropic/v1/messages", code, "reason", headers or {}, io.BytesIO(body))


class Direct(unittest.TestCase):
    def call(self, wire, system="SYS", prompt="PROMPT", deadline=None, cwd=None):
        with opencode(wire):
            return pr.run_claude(prompt, system, "oc_ds", "medium", cwd, deadline=deadline)

    def test_the_streamed_text_is_the_review(self):
        wire = Wire(sse(chunks=["A ", "review ", "text"]))
        self.assertEqual(self.call(wire), "A review text")
        self.assertTrue(wire.response.closed)

    def test_thinking_is_never_part_of_the_review(self):
        self.assertEqual(self.call(Wire(sse("Answer", thinking="secret musings"))), "Answer")

    def test_the_request_disables_thinking_and_carries_the_prompt_and_system(self):
        wire = Wire()
        self.call(wire, system="SYS", prompt="PROMPT")
        body = wire.body()
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual((body["model"], body["stream"], body["max_tokens"]), ("deepseek-v4.1-flash", True, 16000))
        self.assertEqual(body["system"], "SYS" + pr.NO_TOOLS_SYSTEM)
        self.assertEqual(body["messages"], [{"role": "user", "content": "PROMPT"}])
        self.assertEqual(wire.requests[0].full_url, pr.OPENCODE_BASE_URL + "/anthropic/v1/messages")
        self.assertEqual(wire.requests[0].get_method(), "POST")

    def test_the_headers_the_endpoint_needs_are_sent_and_the_key_is_not_in_the_url(self):
        wire = Wire()
        self.call(wire)
        self.assertEqual(wire.header("Authorization"), "Bearer " + KEY)
        self.assertEqual(wire.header("anthropic-version"), "2023-06-01")
        self.assertEqual(wire.header("content-type"), "application/json")
        self.assertTrue(wire.header("user-agent").startswith("curl/"))
        self.assertNotIn(KEY, wire.requests[0].full_url)
        self.assertRegex(wire.header("x-opencode-session"), r"^ses_[0-9a-f]{32}$")

    def test_every_call_has_its_own_session_id(self):
        wire = Wire()
        self.call(wire)
        self.call(wire)
        self.assertNotEqual(wire.header("x-opencode-session", 0), wire.header("x-opencode-session", 1))

    def test_usage_is_counted_in_the_shape_the_cli_path_uses(self):
        pr.usage_begin()
        try:
            self.call(Wire(sse(usage={"output_tokens": 345, "input_tokens": 0})))
            acc = pr.usage_end()
        finally:
            pr.USAGE.acc = None
        side = acc["opencode"]
        self.assertEqual((side["calls"], side["input_tokens"], side["output_tokens"], side["total"]), (1, 120, 345, 465))
        self.assertEqual(acc["claude"]["calls"], 0)

    def test_the_cli_is_not_started(self):
        with mock.patch.object(pr, "cli_run", side_effect=AssertionError("cli")), mock.patch.object(pr.isolation, "sandbox", side_effect=AssertionError("sandbox")):
            self.assertEqual(self.call(Wire()), "A review")

    def test_a_call_with_a_checkout_still_goes_through_the_cli(self):
        done = mock.Mock(returncode=0, stdout='{"type":"result","result":"from cli","usage":{}}', stderr="")
        wire = Wire()
        with mock.patch.object(pr, "cli_run", mock.Mock(return_value=done)) as run, mock.patch.object(pr.isolation, "sandbox", mock.MagicMock()):
            self.assertEqual(self.call(wire, cwd="/work/x"), "from cli")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(wire.requests, [])

    def test_a_claude_model_never_goes_direct(self):
        done = mock.Mock(returncode=0, stdout='{"type":"result","result":"from cli","usage":{}}', stderr="")
        wire = Wire()
        with opencode(wire), mock.patch.object(pr, "cli_run", mock.Mock(return_value=done)) as run, mock.patch.object(pr.isolation, "sandbox", mock.MagicMock()):
            self.assertEqual(pr.run_claude("p", "s", "sonnet", "low", None), "from cli")
        self.assertEqual((run.call_count, wire.requests), (1, []))

    def test_the_slot_semaphore_wraps_the_direct_call(self):
        slots, peak, now, lock = threading.BoundedSemaphore(2), [0], [0], threading.Lock()

        def slow(req, timeout):
            with lock:
                now[0] += 1
                peak[0] = max(peak[0], now[0])
            time.sleep(0.05)
            with lock:
                now[0] -= 1
            return FakeResponse(sse())
        with mock.patch.object(pr, "OPENCODE_SLOT", slots), opencode(slow):
            threads = [threading.Thread(target=pr.run_claude, args=("p", "S", "oc_ds", "low", None)) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(peak[0], 2)

    def test_the_call_timeout_is_the_opencode_one_and_a_deadline_shortens_it(self):
        wire = Wire()
        self.call(wire)
        self.assertEqual(wire.timeouts[-1], pr.OPENCODE_CALL_TIMEOUT)
        self.call(wire, deadline=time.time() + 30)
        self.assertLessEqual(wire.timeouts[-1], 30)

    def test_an_expired_deadline_refuses_the_call_before_any_request(self):
        wire = Wire()
        with self.assertRaises(pr.ReviewerStalled):
            self.call(wire, deadline=time.time() - 5)
        self.assertEqual(wire.requests, [])

    def test_a_missing_key_is_named_without_a_request(self):
        wire = Wire()
        with opencode(wire, key=""), self.assertRaisesRegex(RuntimeError, "API key is not set"):
            pr.run_claude("p", "s", "oc_ds", "low", None)
        self.assertEqual(wire.requests, [])

    def test_the_direct_entry_point_refuses_an_empty_key_too(self):
        wire = Wire()
        with opencode(wire, key=""), self.assertRaisesRegex(RuntimeError, "API key is not set"):
            direct.complete("p", "s", "oc_ds", 5)
        self.assertEqual(wire.requests, [])

    def test_a_reply_that_never_finishes_stalls_at_the_timeout_and_frees_the_socket(self):
        release = threading.Event()
        response = FakeResponse([])
        response.readline = lambda limit=-1: (release.wait(10), b"")[1]
        response.fp.raw._sock.shutdown.side_effect = lambda *a: release.set()
        with opencode(lambda req, timeout: response), mock.patch.object(pr, "OPENCODE_CALL_TIMEOUT", 0.3), \
                self.assertRaisesRegex(pr.ReviewerStalled, "did not finish within 0.3 seconds") as ctx:
            try:
                pr.run_claude("p", "s", "oc_ds", "low", None)
            finally:
                release.set()
        self.assertIsInstance(ctx.exception, pr.ReviewerStalled)
        response.fp.raw._sock.shutdown.assert_called()

    def test_a_socket_timeout_is_a_stall_too(self):
        for error in (TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out"))):
            with self.assertRaisesRegex(pr.ReviewerStalled, "did not finish within"):
                self.call(Wire(error=error))

    def test_cancelling_the_review_stops_the_call_at_once(self):
        release = threading.Event()
        response = FakeResponse([])
        response.readline = lambda limit=-1: (release.wait(10), b"")[1]
        response.fp.raw._sock.shutdown.side_effect = lambda *a: release.set()
        trace = progress.begin("oc_ds", "medium")
        self.addCleanup(progress.end)
        threading.Timer(0.3, trace.cancel).start()
        started = time.monotonic()
        try:
            with opencode(lambda req, timeout: response), self.assertRaisesRegex(RuntimeError, "cancelled"):
                pr.run_claude("p", "s", "oc_ds", "low", None)
        finally:
            release.set()
        self.assertLess(time.monotonic() - started, 3)
        response.fp.raw._sock.shutdown.assert_called()
        self.assertEqual(trace.calls, set())

    def test_a_review_cancelled_before_the_call_makes_no_progress(self):
        trace = progress.begin("oc_ds", "medium")
        self.addCleanup(progress.end)
        trace.cancel()
        wire = Wire()
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.call(wire)
        self.assertEqual(wire.requests, [])

    def test_cancelling_a_trace_stops_every_direct_call_it_has_and_a_committed_one_refuses(self):
        stopped = []
        trace = progress.Trace("oc_ds", "medium")
        trace.calls.add(lambda: stopped.append(1))
        self.assertTrue(trace.cancel())
        self.assertEqual(stopped, [1])
        done = progress.Trace("oc_ds", "medium")
        done.calls.add(lambda: stopped.append(2))
        self.assertTrue(done.commit())
        self.assertFalse(done.cancel())
        self.assertEqual(stopped, [1])

    def test_the_live_feed_shows_the_streamed_text_and_the_tokens(self):
        trace = progress.begin("oc_ds", "medium")
        self.addCleanup(progress.end)
        self.call(Wire(sse(chunks=["Hello ", "there"])))
        snap = trace.snapshot()
        self.assertIn(("output", "Hello there"), [(e["kind"], e["text"]) for e in snap["events"]])
        self.assertEqual(snap["stats"]["calls"], 1)
        self.assertEqual(snap["stats"]["tokens"], 150)

    def test_an_empty_reply_is_an_error_that_names_the_stop_reason(self):
        with self.assertRaisesRegex(RuntimeError, r"empty result \(stop reason: max_tokens\)"):
            self.call(Wire(sse(text="", thinking="all tokens spent thinking", stop="max_tokens")))

    def test_a_reply_of_only_spaces_is_empty(self):
        with self.assertRaisesRegex(RuntimeError, "empty result"):
            self.call(Wire(sse("  \n ")))

    def test_a_reply_with_a_secret_is_discarded(self):
        for text in ("see " + KEY + " here", "token ghp_" + "a" * 30):
            with self.assertRaisesRegex(RuntimeError, "looks like a secret") as ctx:
                self.call(Wire(sse(text)))
            self.assertNotIn(KEY, str(ctx.exception))

    def test_a_printed_tool_call_is_a_stall_of_its_own_kind(self):
        with self.assertRaises(pr.PrintedToolCall):
            self.call(Wire(sse("<｜DSML｜function_calls> <invoke name=\"Read\">")))

    def test_a_stream_that_ends_early_is_not_taken_as_a_review(self):
        with self.assertRaisesRegex(RuntimeError, "closed the stream"):
            self.call(Wire(sse("half a rev", end=False)))

    def test_an_error_event_in_the_stream_is_reported(self):
        lines = sse("part", end=False) + [b'data: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}\n']
        with self.assertRaisesRegex(RuntimeError, "overloaded_error: Overloaded"):
            self.call(Wire(lines))

    def test_http_failures_are_classified_and_scrubbed(self):
        cases = ((429, "rate limit reached", {"Retry-After": "12"}, "retry after 12"), (503, "overloaded or down", {}, "HTTP 503"), (529, "overloaded or down", {}, "HTTP 529"),
                 (403, "refused the call", {}, "HTTP 403"), (400, "refused the call", {}, "HTTP 400"))
        for code, why, headers, extra in cases:
            body = json.dumps({"error": {"message": f"bad Bearer {KEY} and key {KEY}"}}).encode()
            with self.assertRaisesRegex(RuntimeError, why) as ctx:
                self.call(Wire(error=http_error(code, body, headers)))
            self.assertIn(extra, str(ctx.exception))
            self.assertIn(f"HTTP {code}", str(ctx.exception))
            self.assertNotIn(KEY, str(ctx.exception))
            self.assertNotIsInstance(ctx.exception, pr.ReviewerStalled)

    def test_only_a_retired_or_excluded_model_is_remembered_as_gone(self):
        def refusal(kind, message):
            return json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()

        working = ((400, refusal("invalid_request_error", "Upstream request failed: Model 'x' does not support reasoning_effort='none'")),
                   (400, b"not json"), (400, b'{"error": "text"}'), (400, b"[1]"), (404, b""), (429, b""), (500, b""))
        retired = ((400, refusal("api_error", "Model deepseek-v4.1-flash isn't included in OpenCode Go. See the models it includes.")),
                   (410, refusal("ModelDeprecated", "Model deepseek-v4.1-flash has been deprecated. Use step-5 instead.")), (410, b""))
        for code, body in working:
            with mock.patch.dict(direct.GONE, clear=True):
                with self.assertRaises(RuntimeError) as ctx:
                    self.call(Wire(error=http_error(code, body)))
                self.assertNotIsInstance(ctx.exception, direct.ModelGone, body)
                self.assertEqual(direct.GONE, {}, body)
        for code, body in retired:
            with mock.patch.dict(direct.GONE, clear=True):
                with self.assertRaisesRegex(direct.ModelGone, f"HTTP {code}"):
                    self.call(Wire(error=http_error(code, body)))
                self.assertEqual(list(direct.GONE), ["deepseek-v4.1-flash"])
                self.assertEqual(direct.live(MODELS), {})

    def test_a_cli_review_remembers_a_retired_model_and_does_not_try_it_again(self):
        def refused(code, message):
            line = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": code, "result": f"API Error: {code} {message}"}
            return mock.Mock(returncode=1, stdout=json.dumps(line), stderr="")

        working = ((400, "Upstream request failed: Model 'x' does not support reasoning_effort='none'"), (429, "slow down"), (500, "down"))
        retired = ((410, "Model deepseek-v4.1-flash is deprecated. Use step-5 instead."), (400, "Model deepseek-v4.1-flash isn't included in OpenCode Go."))
        for code, message in working + retired:
            run = mock.Mock(return_value=refused(code, message))
            with mock.patch.dict(direct.GONE, clear=True), mock.patch.object(pr, "cli_run", run), mock.patch.object(pr.isolation, "sandbox", mock.MagicMock()):
                with self.assertRaisesRegex(RuntimeError, f"API Error: {code}"):
                    self.call(Wire(), cwd="/work/x")
                if (code, message) in working:
                    self.assertEqual(direct.GONE, {}, message)
                    continue
                self.assertEqual(direct.GONE, {"deepseek-v4.1-flash": message})
                with self.assertRaisesRegex(direct.ModelGone, "no longer offers deepseek-v4.1-flash"):
                    self.call(Wire(), cwd="/work/x")
                self.assertEqual(run.call_count, 1)

    def test_an_unreadable_error_body_still_gives_the_status(self):
        error = http_error(502)
        error.read = mock.Mock(side_effect=OSError("gone"))
        with self.assertRaisesRegex(RuntimeError, "HTTP 502"):
            self.call(Wire(error=error))

    def test_other_failures_never_leak_the_key_or_the_prompt(self):
        for error in (urllib.error.URLError(f"tunnel to {KEY} failed"), OSError(f"reset by peer {KEY}"), ValueError(f"Bearer {KEY}")):
            with self.assertRaisesRegex(RuntimeError, "OpenCode call failed") as ctx:
                self.call(Wire(error=error), prompt="SECRET-PROMPT")
            self.assertNotIn(KEY, str(ctx.exception))
            self.assertNotIn("SECRET-PROMPT", str(ctx.exception))

    def test_a_reply_that_is_far_too_long_is_refused(self):
        with mock.patch.object(direct, "MAX_REPLY_CHARS", 50), self.assertRaisesRegex(RuntimeError, "too long"):
            self.call(Wire(sse("x" * 80)))


if __name__ == "__main__":
    unittest.main()
