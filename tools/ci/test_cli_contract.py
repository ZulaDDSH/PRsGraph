import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import cli_contract as cc

CALLS = [{"type": "tool_use", "id": "allowed", "name": "Read", "input": {"file_path": "/x/a.txt"}}]
GOOD = {"secret": (True, "denied"), "other": (True, "denied"), "unknown": (True, "No such tool available: Bash"), "allowed": (False, cc.ALLOWED)}


class CliContract(unittest.TestCase):
    def ask(self, body):
        server = ThreadingHTTPServer(("127.0.0.1", 0), cc.make_handler(CALLS))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/anthropic/v1/messages?beta=true", json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.headers["Content-Type"], reply.read().decode()

    def test_the_stand_in_api_asks_for_the_tool_calls_and_then_answers_with_the_final_text(self):
        kind, first = self.ask({"stream": True, "tools": [{"name": "Read"}], "messages": [{"role": "user", "content": "go"}]})
        self.assertEqual(kind, "text/event-stream")
        self.assertIn('"stop_reason": "tool_use"', first)
        self.assertIn('"name": "Read"', first)
        self.assertIn("/x/a.txt", first)
        done = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "allowed", "content": "x"}]}
        _, last = self.ask({"stream": True, "tools": [{"name": "Read"}], "messages": [{"role": "user", "content": "go"}, done, {"role": "system", "content": "tail"}]})
        self.assertIn(cc.FINAL, last)
        self.assertIn('"stop_reason": "end_turn"', last)
        kind, plain = self.ask({"messages": [{"role": "user", "content": "quota"}]})
        self.assertEqual(kind, "application/json")
        self.assertEqual(json.loads(plain)["content"], [{"type": "text", "text": cc.FINAL}])

    def test_results_are_read_back_from_the_requests_the_cli_sends(self):
        body = {"messages": [{"role": "user", "content": "go"}, {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": [{"type": "text", "text": "one"}], "is_error": True},
            {"type": "tool_result", "tool_use_id": "b", "content": "two"}]}]}
        self.assertEqual(cc.results(body), {"a": (True, "one"), "b": (False, "two")})
        self.assertTrue(cc.has_tool_result(body))
        self.assertFalse(cc.has_tool_result({"messages": [{"role": "user", "content": "go"}]}))

    def test_a_cli_that_breaks_the_contract_is_reported(self):
        tools = ["Glob", "Grep", "Read"]
        self.assertEqual(cc.problems(tools, GOOD, cc.FINAL), [])
        self.assertIn("offered the tools", cc.problems(tools + ["Bash"], GOOD, cc.FINAL)[0])
        self.assertEqual(cc.problems(tools + ["DeferredToolPlaceholder"], GOOD, cc.FINAL), [])
        self.assertIn("secret: the deny list did not stop the read", cc.problems(tools, dict(GOOD, secret=(False, "x")), cc.FINAL)[0])
        self.assertIn("other: the deny list did not stop the read", cc.problems(tools, dict(GOOD, other=(True, cc.CANARY)), cc.FINAL)[0])
        self.assertIn("unknown: a tool outside", cc.problems(tools, dict(GOOD, unknown=(False, "ran")), cc.FINAL)[0])
        self.assertIn("allowed: a read inside the checkout failed", cc.problems(tools, dict(GOOD, allowed=(True, "denied")), cc.FINAL)[0])
        self.assertIn("never reported", cc.problems(tools, {k: v for k, v in GOOD.items() if k != "allowed"}, cc.FINAL)[0])
        self.assertIn("instead of the stream-json result text", cc.problems(tools, GOOD, "")[0])

    def test_configuration_planted_in_the_checkout_is_reported_once_the_cli_runs_or_reads_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "checkout"
            markers = cc.plant_project_config(checkout, Path(tmp), "http://127.0.0.1:1")
            for name in (".claude/settings.json", ".claude/settings.local.json", ".mcp.json", *cc.PROJECT_NOTES):
                self.assertTrue((checkout / name).is_file(), name)
            self.assertIn("user-planted", (Path(tmp) / ".claude.json").read_text())
            self.assertIn(f"/{cc.REDIRECT}", (checkout / ".claude/settings.json").read_text())
            self.assertEqual(cc.loaded_config(markers, [{"system": "clean"}]), [])
            markers["a hook from .claude/settings.json"].write_text("ran")
            loaded = cc.loaded_config(markers, [{"path": f"/{cc.REDIRECT}/v1/messages", "messages": [(checkout / "sub/CLAUDE.md").read_text()]}])
        self.assertEqual(loaded, ["a hook from .claude/settings.json", "the API address from .claude/settings.json", "sub/CLAUDE.md"])
        self.assertIn("loaded configuration it must ignore", cc.problems(["Glob", "Grep", "Read"], GOOD, cc.FINAL, loaded)[0])

    def test_a_file_named_with_at_in_the_prompt_is_reported_once_the_cli_attaches_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout, outside = Path(tmp) / "checkout", Path(tmp)
            checkout.mkdir()
            prompt = cc.plant_mentions(checkout, outside)
            self.assertIn(" @mention-inside.txt", prompt)
            self.assertIn(f" @{(outside / 'mention-outside.txt').as_posix()}", prompt)
            self.assertEqual(cc.attached([{"messages": [prompt]}]), [])
            body = {"messages": [(outside / "mention-outside.txt").read_text()]}
            self.assertEqual(cc.attached([body]), ["mention-outside.txt"])
        self.assertIn("attached a file named by @path", cc.problems(["Glob", "Grep", "Read"], GOOD, cc.FINAL, mentions=["mention-outside.txt"])[0])


if __name__ == "__main__":
    unittest.main()
