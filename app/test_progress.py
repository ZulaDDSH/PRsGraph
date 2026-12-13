import json
import random
import re
import subprocess
import sys
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base, SHA, ONE_FINDING  # sets REPOS before pr_review is imported
import pr_review as pr
import errorlog
import progress

ROOT = "/work/checkouts/o__a-1-abc/"
SECRET = "proxysecretvalue_1234567890"


def se(event):
    return json.dumps({"type": "stream_event", "event": event})


def stream(text="Looks fine.", path=ROOT + "src/app.py", msg="msg_1", partial=True, tokens=(100, 20)):
    """A stream-json run shaped like the CLI's own output: a Read call, a thinking estimate, then the answer streamed in chunks."""
    lines = [json.dumps({"type": "system", "subtype": "init", "tools": ["Read"]}),
             se({"type": "message_start", "message": {"id": "msg_0"}}),
             se({"type": "content_block_start", "content_block": {"type": "tool_use", "name": "Read", "input": {}}}),
             json.dumps({"type": "assistant", "message": {"id": "msg_0", "content": [{"type": "tool_use", "name": "Read", "input": {"file_path": path, "offset": 10, "limit": 40}}]}}),
             json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "1\tx"}]}}),
             json.dumps({"type": "assistant", "message": {"id": "msg_0", "content": [{"type": "tool_use", "name": "Grep", "input": {"pattern": "retry", "path": ROOT + "src"}}]}}),
             json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "Permission to read /run/secrets denied"}]}}),
             se({"type": "message_start", "message": {"id": msg}}),
             json.dumps({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 50}),
             json.dumps({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 201})]
    if partial:
        lines.append(se({"type": "content_block_start", "content_block": {"type": "text", "text": ""}}))
        half = len(text) // 2
        lines += [se({"type": "content_block_delta", "delta": {"type": "text_delta", "text": text[:half]}}),
                  se({"type": "content_block_delta", "delta": {"type": "text_delta", "text": text[half:]}})]
    lines.append(json.dumps({"type": "assistant", "message": {"id": msg, "content": [{"type": "text", "text": text}]}}))
    result = {"type": "result", "subtype": "success", "is_error": False, "result": text, "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1]}}
    lines += [json.dumps(result), json.dumps({"type": "system", "subtype": "task_summary", "detail": None})]
    return lines, json.dumps(result)


class Listener(unittest.TestCase):
    def feed(self, **kw):
        trace = progress.Trace("sonnet", "medium", [SECRET])
        trace.step("Review by Sonnet 5.5")
        on_line = progress.listener(trace, Path(ROOT))
        for line in stream(**kw)[0]:
            on_line(line)
        on_line("not json")
        return trace, trace.snapshot()

    def test_tools_thinking_and_streamed_text(self):
        trace, snap = self.feed(text="Looks fine overall.")
        kinds = [(e["kind"], e["text"]) for e in snap["events"]]
        self.assertIn(("tool", "Reading src/app.py, lines 10 to 50"), kinds)
        self.assertIn(("tool", 'Searching for "retry" in src'), kinds)
        self.assertIn(("thinking", "Thinking (about 201 tokens so far)"), kinds)
        self.assertEqual([t for k, t in kinds if k == "output"], ["Looks fine overall."])  # streamed once, not repeated by the full message
        self.assertTrue(any(k == "warn" and "refused" in t for k, t in kinds))
        self.assertEqual(snap["files"], ["src/app.py"])
        self.assertEqual((snap["stats"]["tokens"], snap["stats"]["tool_calls"], snap["steps"][0]["tokens"]), (120, 2, 120))

    def test_whole_messages_show_when_the_stream_has_no_chunks(self):
        _, snap = self.feed(text="One block.", partial=False)
        self.assertEqual([e["text"] for e in snap["events"] if e["kind"] == "output"], ["One block."])

    def test_a_secret_split_across_chunks_is_removed(self):
        _, snap = self.feed(text=f"key is {SECRET} and ghp_{'A' * 36} end")
        out = json.dumps(snap)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("ghp_" + "A" * 36, out)
        self.assertIn("key is", out)

    def test_a_secret_at_a_cut_is_removed_before_the_text_is_shortened(self):
        trace = progress.Trace("sonnet", "low", [SECRET])
        trace.step("Review", "x" * (progress.MAX_DETAIL - 8) + SECRET)
        trace.event("output", "x" * (progress.MAX_LINE - 8) + SECRET)
        on_line = progress.listener(trace, None)
        on_line(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "x" * 292 + SECRET}]}}))
        on_line(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Grep", "input": {"pattern": "x" * 192 + SECRET}}]}}))
        first = json.dumps(trace.snapshot())
        trace.detail("y" * (progress.MAX_DETAIL - 8) + SECRET)
        self.assertFalse(SECRET[:8] in first + json.dumps(trace.snapshot()), "part of a secret survived a cut")

    def test_a_secret_at_the_end_of_a_full_line_moves_whole_to_the_next_one(self):
        trace = progress.Trace("sonnet", "low", [SECRET])
        trace.stream("output", "x " * (progress.MAX_LINE // 2 - 10) + SECRET[:12])
        trace.stream("output", SECRET[12:] + " done" + "." * 20)
        events = trace.snapshot()["events"]
        self.assertEqual(len(events), 2)
        sent = json.dumps(events)
        self.assertFalse(SECRET[:8] in sent or SECRET[12:] in sent, "part of a secret survived a line break")
        self.assertTrue(events[1]["text"].startswith("[removed] done"))

    def streamed(self, *deltas):
        trace = progress.Trace("sonnet", "low", [SECRET])
        for delta in deltas:
            trace.stream("output", delta)
        return [e["text"] for e in trace.snapshot()["events"]]

    def test_a_full_line_loses_no_text(self):
        for deltas in (["a " + "y" * 5990, "z" * 50 + " TAILWORD"], ["q," * (progress.MAX_LINE * 3 // 2)], ["word,%d " % n for n in range(2000)],
                       ["k%d," % n for n in range(3000)]):
            lines = self.streamed(*deltas)
            self.assertEqual("".join(lines), "".join(deltas))
            self.assertLessEqual(max(map(len, lines)), progress.MAX_LINE)

    def test_a_secret_without_a_space_near_a_cut_is_never_shown_in_parts(self):
        token = "ghp_" + "Q7" * 18
        for secret, body in ((token, "Q7Q7"), (SECRET, SECRET[:8]), (SECRET, SECRET[-8:])):
            for start in range(progress.MAX_LINE - len(secret) - 2, progress.MAX_LINE + 3, 3):
                filler = ("y," * progress.MAX_LINE)[:start - 1] + ","
                for deltas in ([filler + secret + ",y" * 100], [filler + secret[:6], secret[6:] + ",y" * 100],
                               [filler + secret[:14], secret[14:] + ",y" * 100]):
                    self.assertNotIn(body, "|".join(self.streamed(*deltas)), (start, len(deltas[0])))

    def test_a_stored_value_across_a_cut_does_not_cost_a_later_header_its_keyword(self):
        start = ("y," * progress.MAX_LINE)[:progress.MAX_LINE - 5]
        first = start + SECRET + "y," * 1100 + " Authorization: Bearer Zq9"
        self.assertNotIn("Zq9Zq9", "|".join(self.streamed(first, "Zq9" * 20)))

    def test_the_raw_pass_over_a_line_waits_until_the_first_cut_is_unsafe(self):
        spies = [(mock.Mock(wraps=pattern), repl) for pattern, repl in errorlog.PATTERNS]
        with mock.patch.object(errorlog, "PATTERNS", spies):
            lines = self.streamed("plain words " * 1000)
        self.assertGreater(len(lines), 1)
        self.assertEqual([spy.finditer.call_count for spy, _ in spies], [0] * len(spies))

    def test_a_key_or_header_that_is_still_arriving_stays_with_its_start(self):
        filler = "y " * (progress.MAX_LINE // 2 - 100)
        label = "RSA PRIVATE" + " KEY-----\n"
        key = ["-----BEGIN " + label] + ["MIIEpQIBAAK\n"] * 60 + ["-----END " + label]
        self.assertNotIn("MIIEpQ", "|".join(self.streamed(filler, *key)))
        lines = self.streamed("y " * (progress.MAX_LINE // 2 - 1) + "Authorization: ", "madeUpValue123")
        self.assertNotIn("madeUpValue", "|".join(lines))

    def test_the_search_for_a_cut_is_bounded(self):
        trace = progress.Trace("sonnet", "low", [])
        calls = []
        trace.scrub = lambda text: calls.append(1) or re.sub(r"token=[a.]+", "[removed]", text)
        text, most = "token=" + "a." * 3500, 0
        for at in range(0, len(text), 50):
            before = len(calls)
            trace.stream("output", text[at:at + 50])
            most = max(most, len(calls) - before)
        self.assertGreater(most, 0)
        self.assertLessEqual(most, 3 * 12 + 1)
        calls.clear()
        trace.scrub = lambda text: calls.append(1) or "#%d" % len(calls)
        trace.end_line()
        trace.stream("output", "token=ab " * 800)
        self.assertEqual(len(calls), 3 * 12 + 1)

    def test_dense_secrets_streamed_in_pieces_never_lose_their_keyword(self):
        for lead, after in (("Authorization: Bearer ", "\n"), ("Authorization: Bearer ", " "), ("Authorization: Bearer ", ","), ("api_token = ", " "),
                            ("?token=", "&x=1")):
            for size, seed in ((size, seed) for size in (40, 120, 600) for seed in range(3)):
                rng, text = random.Random(seed), ""
                while len(text) < 14000:
                    text += lead + "Zq9" * ((size + rng.randrange(-size // 4, size // 4)) // 3) + after
                deltas = []
                while text:
                    step = rng.randrange(1, 80)
                    deltas.append(text[:step])
                    text = text[step:]
                self.assertNotIn("Zq9Zq9", "|".join(self.streamed(*deltas)), (lead, after, size, seed))

    def test_a_value_longer_than_a_line_is_removed_before_it_is_cut(self):
        self.assertNotIn("Q7Q7", "|".join(self.streamed("token=" + "Q7" * 3500)))

    def test_a_keyword_stays_with_a_short_value_that_is_still_arriving(self):
        lines = self.streamed("y " * (progress.MAX_LINE // 2 - 4) + "bearer ", "abc", "Def4567890")
        self.assertNotIn("Def4567890", "|".join(lines))

    def test_only_changes_after_a_version_are_sent(self):
        trace, snap = self.feed()
        later = trace.snapshot(snap["ver"])
        self.assertEqual(later["events"], [])
        trace.stream("output", "more")
        self.assertEqual([e["text"] for e in trace.snapshot(snap["ver"])["events"]], ["more"])
        self.assertEqual(len(later["steps"]), 1)  # the timeline always comes whole

    def test_feed_is_capped_and_stored_copy_keeps_every_stage(self):
        trace = progress.Trace("sonnet", "low")
        for i in range(progress.MAX_EVENTS + 50):
            if i % 100 == 0:
                trace.step(f"Stage {i}")
            trace.event("output", "x" * 400)
        snap = trace.snapshot(stored=True)
        self.assertLessEqual(sum(len(e["text"]) for e in snap["events"] if e["kind"] != "step"), progress.MAX_STORED)
        self.assertGreater(snap["dropped"], 0)
        self.assertNotIn("v", snap["events"][0])
        self.assertEqual(len(snap["steps"]), 5)

    def test_listener_errors_never_reach_the_review(self):
        trace = progress.Trace("sonnet", "low")
        on_line = progress.listener(trace, None)
        for line in ('{"type": "assistant", "message": {"content": [7, {"type": "tool_use", "name": "Glob", "input": {"pattern": "*.py"}}]}}',
                     '{"type": "stream_event", "event": "x"}', '[1, 2]', '{"type": "user", "message": {"content": [{"type": "tool_result", "is_error": true, "content": [{"text": "no"}]}]}}'):
            on_line(line)
        self.assertEqual([e["text"] for e in trace.snapshot()["events"]], ["Listing files matching *.py", "The tool refused: no"])


class Cli(unittest.TestCase):
    def script(self, body):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        path = tmp / "fake_cli.py"
        path.write_text(body)
        return [sys.executable, str(path)]

    def test_lines_arrive_as_they_are_printed_and_only_the_result_is_kept(self):
        lines, result = stream()
        cmd = self.script("import sys\nsys.stdin.read()\nfor l in %r:\n    print(l, flush=True)\nprint('warn', file=sys.stderr)\n" % (lines,))
        seen = []
        out = progress.run_cli(cmd, input="p" * 200_000, timeout=30, cwd=None, env=None, on_line=seen.append)
        self.assertEqual((out.returncode, out.stdout, out.stderr.strip()), (0, result, "warn"))
        self.assertEqual(seen, lines)
        self.assertEqual(pr.parse_cli_output(out.stdout + "\n" + lines[-1]), ("Looks fine.", {"input_tokens": 100, "output_tokens": 20}))

    def test_rate_limit_events_are_retained_for_the_usage_fallback(self):
        event = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.4}})
        result = json.dumps({"type": "result", "result": "ok"})
        cmd = self.script("import sys\nsys.stdin.read()\nfor l in %r:\n print(l, flush=True)\n" % ([event, result],))
        out = progress.run_cli(cmd, input="", timeout=30, cwd=None, env=None)
        self.assertEqual(out.stdout.splitlines(), [event, result])

    def test_a_listener_that_fails_does_not_stop_the_run(self):
        cmd = self.script("print('{\"type\": \"result\", \"result\": \"ok\"}')\n")
        out = progress.run_cli(cmd, input="", timeout=30, cwd=None, env=None, on_line=lambda line: 1 / 0)
        self.assertEqual(pr.parse_cli_output(out.stdout)[0], "ok")

    def test_timeout_kills_the_cli(self):
        cmd = self.script("import time\nprint('started', flush=True)\ntime.sleep(30)\n")
        with self.assertRaises(subprocess.TimeoutExpired):
            progress.run_cli(cmd, input="", timeout=0.5, cwd=None, env=None)

    def test_run_claude_asks_for_the_stream(self):
        seen = {}

        def fake(cmd, **kw):
            seen.update(cmd=cmd, on_line=kw["on_line"])
            return subprocess.CompletedProcess(cmd, 0, stream()[1], "")
        with mock.patch.object(pr, "cli_run", fake), mock.patch.object(pr, "secret_values", lambda: []):
            self.assertEqual(pr.run_claude("p", "s", "sonnet", "low", None), "Looks fine.")
        self.assertEqual(seen["cmd"][seen["cmd"].index("--output-format") + 1], "stream-json")
        self.assertIn("--verbose", seen["cmd"])
        self.assertIn("--include-partial-messages", seen["cmd"])
        self.assertTrue(callable(seen["on_line"]))


class ReviewJob(Base):
    def gh(self, path, accept=None):
        if accept and "diff" in accept:
            return b"diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-a\n+b\n"
        return json.dumps({"number": 1, "title": "Fix retries", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1,
                           "additions": 1, "deletions": 1}).encode()

    def process(self, fail=False):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": True, "auto_post": False})
        during = []

        def fake_cli(cmd, **kw):
            if fail and "skeptical" not in cmd[cmd.index("--append-system-prompt") + 1]:
                raise RuntimeError("API Error: 529 overloaded")
            key = ("o/a", 1, SHA, "sonnet")
            during.append((pr.entries({"repo": "o/a", "number": 1, "sha": SHA})[0], progress.route(f"repo=o/a&n=1&sha={SHA}&model=sonnet")))
            lines, result = stream("Looks fine." + ONE_FINDING, path=str(kw["cwd"]) + "/src/app.py")
            for line in lines:
                kw["on_line"](line)
            self.assertIs(pr.RUNNING[key]["progress"], progress.current())
            return subprocess.CompletedProcess(cmd, 0, result, "")
        with mock.patch.object(pr, "gh", self.gh), mock.patch.object(pr, "ci_summary", lambda *a: "build: success\ntest: failure"), \
                mock.patch.object(pr, "checkout", lambda *a: tmp), mock.patch.object(pr, "cli_run", fake_cli), mock.patch.object(pr, "secret_values", lambda: []):
            pr.queue_pr("o/a", 1, "sonnet", "medium", [{"repo": "o/a", "number": 1, "sha": SHA}])
            queued = progress.route(f"repo=o/a&n=1&sha={SHA}&model=sonnet")
            pr.process_job(pr.JOBS.get_nowait())
        return queued, during, pr.load_review("o/a", 1, SHA, "sonnet")

    def test_stages_are_live_while_running_and_stored_after(self):
        queued, during, review = self.process()
        self.assertEqual((queued[0], queued[1]["state"], queued[1]["position"], queued[1]["total"]), (200, "queued", 1, 1))
        row, (code, live) = during[0]
        self.assertEqual((row["state"], row["live"]["step"]), ("running", "Review by Sonnet 5.5"))
        self.assertEqual((code, live["live"], live["state"]), (200, True, "running"))
        self.assertNotIn("files", live)
        self.assertEqual(review["progress"]["files"], ["src/app.py"])
        names = [s["name"] for s in review["progress"]["steps"]]
        self.assertEqual(names, ["Reading the pull request", "Fetching the diff", "Reading CI results", "Reading earlier findings and comments",
                                 "Loading learned lessons", "Checking out the code", "Review by Sonnet 5.5", "Second check by Sonnet 5.5", "Saving findings"])
        steps = {s["name"]: s for s in review["progress"]["steps"]}
        self.assertEqual(steps["Reading CI results"]["detail"], "2 checks, 1 failing")
        self.assertEqual(steps["Fetching the diff"]["detail"], "1 file")
        self.assertTrue(all(s["finished"] is not None and s["finished"] >= s["started"] for s in steps.values()))
        self.assertEqual(review["progress"]["state"], "done")
        self.assertIn("Reading src/app.py, lines 10 to 50", [e["text"] for e in review["progress"]["events"]])
        self.assertEqual(review["progress"]["stats"]["tokens"], 240)
        code, stored = progress.route(f"repo=o/a&n=1&sha={SHA}&model=sonnet")
        self.assertEqual((code, stored["live"], stored["state"], len(stored["steps"])), (200, False, "done", 9))
        # Every answer carries the server's clock, so the page can count running time without trusting the viewer's clock.
        self.assertTrue(all(isinstance(body.get("now"), float) for body in (queued[1], live, stored)))

    def test_a_failed_review_keeps_its_stages(self):
        _, _, review = self.process(fail=True)
        self.assertEqual((review["state"], review["progress"]["state"]), ("failed", "failed"))
        self.assertEqual(review["progress"]["steps"][-1]["state"], "failed")
        self.assertIn("529", review["progress"]["error"])

    def test_route_checks_its_input(self):
        with mock.patch.object(pr, "REPOS", ["o/a"]):
            for q in ("repo=x/y&n=1&sha=abc&model=sonnet", "repo=o/a&n=x&sha=abc&model=sonnet", "repo=o/a&n=1&sha=a/b&model=sonnet",
                      "repo=o/a&n=1&sha=abc&model=gpt", "repo=o/a&n=1&sha=abc&model=sonnet&after=-1"):
                self.assertEqual(progress.route(q)[0], 400, q)
            self.assertEqual(progress.route("repo=o/a&n=1&sha=abc&model=sonnet")[0], 404)
            pr.save_review("o/a", 2, SHA, "sonnet", {"state": "done", "model": "sonnet", "effort": "low", "finished": 1})
            code, body = progress.route(f"repo=o/a&n=2&sha={SHA}&model=sonnet")
            self.assertEqual((code, body["missing"], body["steps"]), (200, True, []))

    def test_queue_shows_what_runs_ahead(self):
        prs = [{"repo": "o/a", "number": n, "sha": SHA} for n in (1, 2, 3)]
        with mock.patch.object(pr, "REPOS", ["o/a"]):
            for p in prs:
                pr.queue_pr("o/a", p["number"], "sonnet", "low", prs)
            pr.RUNNING[("o/a", 1, SHA, "sonnet")].update(state="running", progress=progress.Trace("sonnet", "low"))
            pr.QUEUE.remove(("o/a", 1, SHA, "sonnet"))
            code, body = progress.route(f"repo=o/a&n=3&sha={SHA}&model=sonnet")
            rows = pr.entries({"repo": "o/a", "number": 3, "sha": SHA})
        self.assertEqual((body["position"], body["total"], [a["number"] for a in body["ahead"]], [r["number"] for r in body["running"]]), (2, 2, [2], [1]))
        self.assertEqual((rows[0]["position"], rows[0]["queue_total"]), (2, 2))
        self.assertEqual(pr.brief(rows[0])["position"], 2)


if __name__ == "__main__":
    unittest.main()
