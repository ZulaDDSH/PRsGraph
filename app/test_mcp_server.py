import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fixtures import ANTHROPIC_KEY, LINEAR_KEY, OPENCODE_KEY, Env  # sets REPOS before pr_review is imported
import mcp_core as core
import mcp_linear
import mcp_server as server

APP = Path(__file__).resolve().parent
FINDING = {"id": "F1", "path": "src/a.py", "line": 12, "severity": "high", "kind": "security", "title": "SQL injection in login", "status": "open"}


def store(*items):
    return {"findings": [dict(FINDING, **i) for i in items], "rounds": [], "next": 9}


def rpc(method, params=None, rid=1, ctx=None):
    msg = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        msg["params"] = params
    return server.handle_message(msg, ctx)


def call(name, arguments=None, ctx=None):
    return rpc("tools/call", {"name": name, "arguments": {} if arguments is None else arguments}, ctx=ctx)["result"]


def text(result):
    return result["content"][0]["text"]


def data(result):
    assert not result["isError"], text(result)
    return json.loads(text(result))


class Protocol(unittest.TestCase):
    def test_initialize_negotiates_the_protocol_version(self):
        for version in server.SUPPORTED:
            result = rpc("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})["result"]
            self.assertEqual(result["protocolVersion"], version)
            self.assertEqual(result["serverInfo"]["name"], "pr-review")
            self.assertIn("tools", result["capabilities"])
        self.assertEqual(rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(rpc("initialize", [])["error"]["code"], -32602)

    def test_notifications_get_no_reply_and_ping_works(self):
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "id": 4, "result": {}}))
        self.assertEqual(rpc("ping"), {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_unknown_method_and_bad_messages_are_json_rpc_errors(self):
        self.assertEqual(rpc("resources/list", rid="a")["error"]["code"], -32601)
        self.assertEqual(rpc("resources/list", rid="a")["id"], "a")
        for bad in (5, "x", {"id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 1}, {"jsonrpc": "2.0", "id": True, "method": "ping"}, {"jsonrpc": "2.0", "id": [1], "method": "ping"}):
            self.assertEqual(server.handle_message(bad)["error"]["code"], -32600, bad)
            self.assertIsNone(server.handle_message(bad)["id"])

    def test_malformed_json_and_batches(self):
        for line in (b"{not json", b"\xff\xfe", b""):
            self.assertEqual(server.process(line)["error"]["code"], -32700)
        out = server.process(b'[{"jsonrpc":"2.0","id":1,"method":"ping"},{"jsonrpc":"2.0","method":"notifications/initialized"}]')
        self.assertEqual(out, [{"jsonrpc": "2.0", "id": 1, "result": {}}])
        self.assertEqual(server.process(b"[]")["error"]["code"], -32600)
        self.assertIsNone(server.process(b'[{"jsonrpc":"2.0","method":"notifications/initialized"}]'))

    def test_serve_writes_one_json_line_per_reply_and_survives_garbage_and_huge_lines(self):
        lines = b'\n{"jsonrpc":"2.0","id":1,"method":"ping"}\nnot json\n{"jsonrpc":"2.0","method":"notifications/initialized"}\n' + b"x" * 300 + b'\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
        out = io.BytesIO()
        with mock.patch.object(server, "MAX_LINE", 100):
            server.serve(io.BytesIO(lines), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r.get("id") for r in replies], [1, None, None, 2])
        self.assertEqual([r["error"]["code"] for r in replies[1:3]], [-32700, -32600])

    def test_an_internal_error_is_a_json_rpc_error_without_details(self):
        with mock.patch.dict(server.METHODS, {"ping": lambda params, ctx: 1 / 0}), mock.patch.object(server, "log"):
            self.assertEqual(rpc("ping")["error"], {"code": -32603, "message": "internal error"})

    def test_tools_list_schemas_are_sane(self):
        tools = rpc("tools/list")["result"]["tools"]
        json.dumps(tools)
        names = [t["name"] for t in tools]
        self.assertEqual(len(names), len(set(names)))
        want = {"review_list_prs", "review_get_findings", "review_run", "review_cancel", "review_post_disproval", "linear_search_issues", "linear_get_issue", "linear_create_issue", "linear_update_issue",
                "linear_add_comment", "linear_list_teams", "linear_issue_from_finding", "list_models", "ask_model", "review_summarize_for_linear",
                "review_ready_to_merge", "review_pr_status", "github_read", "agent_token_create", "agent_token_list", "agent_token_revoke",
                "review_disprove_finding", "review_list_learnings", "review_decide_learning", "review_ci_status", "review_submit_bundle", "review_apply_suggestions"} | {t["name"] for t in server.mcp_chat.TOOLS} | {t["name"] for t in server.mcp_codegraph.TOOLS} | {t["name"] for t in server.mcp_github.TOOLS} | {t["name"] for t in server.mcp_learning.TOOLS} | {t["name"] for t in server.mcp_re.TOOLS} | {t["name"] for t in server.mcp_runtime.TOOLS}
        self.assertEqual(set(names), want)
        for tool in tools:
            self.assertNotIn("fn", tool)
            self.assertGreater(len(tool["description"]), 30, tool["name"])
            schema = tool["inputSchema"]
            self.assertEqual((schema["type"], schema["additionalProperties"]), ("object", False))
            self.assertLessEqual(set(schema["required"]), set(schema["properties"]), tool["name"])
            for prop, spec in schema["properties"].items():
                self.assertIn(spec["type"], ("string", "integer", "number", "array", "boolean", "object"), prop)
            hints = tool["annotations"]
            self.assertIsInstance(hints["readOnlyHint"], bool)
            self.assertIsInstance(hints["destructiveHint"], bool)
            self.assertEqual(tool["description"].startswith("WRITE"), not hints["readOnlyHint"], tool["name"])
            self.assertFalse(hints["readOnlyHint"] and hints["destructiveHint"])
        by_name = {t["name"]: t["annotations"] for t in tools}
        self.assertTrue(by_name["review_cancel"]["destructiveHint"] and by_name["linear_update_issue"]["destructiveHint"])
        self.assertFalse(by_name["linear_create_issue"]["destructiveHint"])

    def test_unknown_tool_and_bad_params_are_protocol_errors(self):
        self.assertEqual(rpc("tools/call", {"name": "nope"})["error"]["code"], -32602)
        self.assertEqual(rpc("tools/call", {})["error"]["code"], -32602)
        self.assertEqual(rpc("tools/call", "x")["error"]["code"], -32602)


class Audience(unittest.TestCase):
    def test_every_tool_declares_an_audience(self):
        undeclared = sorted(n for n, t in server.TOOLS.items() if t.get("audience") not in ("member", "director", "owner"))
        self.assertEqual(undeclared, [], "a tool registered without an audience")
        self.assertEqual(sorted(n for n, t in server.TOOLS.items() if "allow_member" in t or "director_only" in t), [], "the old audience flags are gone")

    def test_the_audiences_the_audits_corrected_stay_pinned(self):
        pinned = {"flow_board_get": "owner", "flow_board_update": "owner", "chat_doc_delete": "director", "chat_task_delete": "director",
                  "agent_token_create": "owner", "agent_token_list": "owner", "agent_token_revoke": "owner"}
        self.assertEqual({name: server.TOOLS[name]["audience"] for name in pinned}, pinned)
        self.assertEqual(sorted(n for n in server.TOOLS if n.startswith("agent_token_")), sorted(k for k in pinned if k.startswith("agent_token_")))
        member, director = server.Context("member", False), server.Context("boss", False, False, True)
        for name, audience in pinned.items():
            self.assertTrue(server.refusal(server.TOOLS[name], member), name)
            if audience == "owner":
                self.assertTrue(server.refusal(server.TOOLS[name], director), name)

    def test_the_listing_does_not_leak_the_audience(self):
        tools = rpc("tools/list")["result"]["tools"]
        self.assertGreater(len(tools), 50)
        self.assertEqual([t["name"] for t in tools if "audience" in t], [])


class Validation(Env):
    def test_unknown_missing_and_mistyped_arguments_are_rejected(self):
        team = {"team": "ENG", "title": "x"}
        cases = [("linear_get_issue", {"identifier": "ENG-1", "extra": 1}, "unknown argument"), ("linear_get_issue", {}, "missing"),
                 ("linear_get_issue", {"identifier": 5}, "must be a string"), ("linear_get_issue", {"identifier": "ENG-1\n"}, "wrong format"),
                 ("linear_get_issue", {"identifier": "ENG123"}, "wrong format"), ("linear_get_issue", {"identifier": "../x-1"}, "wrong format"),
                 ("linear_search_issues", {"limit": 51}, "between"), ("linear_search_issues", {"limit": 0}, "between"), ("linear_search_issues", {"limit": True}, "must be a integer"),
                 ("linear_search_issues", {"team": "E N"}, "wrong format"), ("linear_create_issue", dict(team, priority=5), "between"),
                 ("linear_create_issue", dict(team, labels="bug"), "must be a array"), ("linear_create_issue", dict(team, labels=[1]), "must be a string"),
                 ("linear_create_issue", dict(team, labels=["a"] * 11), "more than"), ("review_run", {"repo": "no-slash", "number": 1}, "wrong format"),
                 ("review_run", {"repo": "o/a", "number": "1"}, "must be a integer"), ("review_run", {"repo": "o/a", "number": 1, "effort": "max"}, "one of"),
                 ("review_run", {"repo": "o/a", "number": 0}, "between"), ("review_get_findings", [], "must be an object"),
                 ("ask_model", {"model": "sonnet", "prompt": ""}, "characters"), ("ask_model", {"model": "sonnet", "prompt": "x" * 30_001}, "characters"),
                 ("ask_model", {"model": "sonnet", "prompt": "x", "max_tokens": 4001}, "between"),
                 ("linear_issue_from_finding", {"repo": "o/a", "number": 1, "finding_id": "F1; x", "team": "ENG"}, "wrong format")]
        for name, args, why in cases:
            result = call(name, args)
            self.assertTrue(result["isError"], (name, args))
            self.assertIn(why, text(result), (name, args))

    def test_unknown_repository_is_refused_before_any_call(self):
        with mock.patch("mcp_review.api") as api:
            result = call("review_run", {"repo": "evil/repo", "number": 1})
        self.assertTrue(result["isError"])
        self.assertIn("unknown repository", text(result))
        api.assert_not_called()

    def test_repository_names_match_without_regard_to_case(self):
        with mock.patch("mcp_review.api", return_value={"queued": True}) as api:
            call("review_run", {"repo": "O/A", "number": 3})
        self.assertEqual(api.call_args.args, ("POST", "/review/api/run", {"repo": "o/a", "number": 3}))


class Secrets(Env):
    def test_every_error_is_scrubbed_of_the_keys_the_server_holds(self):
        self.put("linear-api-key", LINEAR_KEY)
        self.put("proxy-secret", "proxy-secret-value-123")
        self.put("anthropic-api-key", ANTHROPIC_KEY)
        for secret in (LINEAR_KEY, "proxy-secret-value-123", ANTHROPIC_KEY, "lin_api_" + "Z" * 30):
            with mock.patch.object(mcp_linear, "graphql", side_effect=core.ToolError(f"upstream said {secret}")):
                self.assertNotIn(secret, text(call("linear_list_teams")))
            with mock.patch.object(mcp_linear, "graphql", side_effect=ValueError(f"crash {secret}")), mock.patch.object(server, "log"):
                result = call("linear_list_teams")
            self.assertNotIn(secret, text(result))
            self.assertIn("ValueError", text(result))

    def test_results_never_echo_the_keys(self):
        self.put("linear-api-key", LINEAR_KEY)
        with mock.patch.object(mcp_linear, "graphql", return_value={"teams": {"nodes": [{"key": "ENG", "name": f"name {LINEAR_KEY}"}]}}):
            self.assertNotIn(LINEAR_KEY, text(call("linear_list_teams")))

    def test_logs_are_scrubbed_and_go_to_stderr(self):
        self.put("linear-api-key", LINEAR_KEY)
        err, out = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stderr", err), mock.patch.object(sys, "stdout", out), mock.patch.object(mcp_linear, "graphql", side_effect=ZeroDivisionError(LINEAR_KEY)):
            call("linear_list_teams")
        self.assertNotIn(LINEAR_KEY, err.getvalue())
        self.assertIn("ZeroDivisionError", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_large_results_are_cut_to_valid_json(self):
        out = core.render({"x": "y" * 100_000})
        self.assertLessEqual(len(out), core.OUT_MAX + 200)
        self.assertTrue(json.loads(out)["truncated"])


class Transport(unittest.TestCase):
    def serve(self, handler):
        httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_address[1]}/"

    def test_status_body_redirect_and_size_limit(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                    self.end_headers()
                    return
                body = b"x" * 5000 if self.path == "/big" else b'{"a":1}'
                self.send_response(404 if self.path == "/missing" else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        base = self.serve(Handler)
        get = lambda path, limit=core.MAX_BODY: core.http(core.urllib.request.Request(base + path, headers={"Authorization": "k"}), 5, limit)
        self.assertEqual(get("ok"), (200, b'{"a":1}'))
        self.assertEqual(get("missing"), (404, b'{"a":1}'))
        self.assertEqual(get("redirect")[0], 302)
        with self.assertRaisesRegex(core.ToolError, "size limit"):
            get("big", 100)

    def test_unreachable_hosts_are_tool_errors(self):
        with self.assertRaisesRegex(core.ToolError, "the request failed"):
            core.http(core.urllib.request.Request("http://127.0.0.1:1/"), 2)


class Smoke(unittest.TestCase):
    def run_server(self, messages, models="kimi-k3"):
        with tempfile.TemporaryDirectory() as data_dir, tempfile.TemporaryDirectory() as secrets_dir:
            Path(secrets_dir, "opencode-api-key").write_text(OPENCODE_KEY, encoding="utf-8")
            env = dict(os.environ, DATA_DIR=data_dir, SECRETS_DIR=secrets_dir, REPOS="o/a", OPENCODE_MODELS=models, LINEAR_API_KEY="", ANTHROPIC_API_KEY="", OPENCODE_API_KEY="",
                       PYTHONDONTWRITEBYTECODE="1")
            proc = subprocess.run([sys.executable, str(APP / "mcp_server.py")], input="".join(json.dumps(m) + "\n" for m in messages).encode(), capture_output=True, env=env,
                                  timeout=120, cwd=data_dir)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        return [json.loads(line) for line in proc.stdout.decode().splitlines()], proc.stderr.decode(errors="replace")

    def test_initialize_and_tools_list_over_real_pipes(self):
        replies, _ = self.run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "ping"}])
        self.assertEqual([r["id"] for r in replies], [1, 2, 3])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(len(replies[1]["result"]["tools"]), len(server.TOOLS))

    def test_a_tool_that_loads_the_review_server_keeps_stdout_clean(self):
        tool = lambda rid, name, **args: {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": args}}
        replies, err = self.run_server([tool(1, "list_models"), tool(2, "ask_model", model="sonnet", prompt="x"), tool(3, "linear_list_teams")], models="kimi-k3,bad id!")
        models = {m["name"]: m for m in json.loads(replies[0]["result"]["content"][0]["text"])["models"]}
        self.assertTrue(models["oc_kimi_k3"]["ask_model"])
        self.assertIn("not configured", replies[1]["result"]["content"][0]["text"])
        self.assertIn("not configured", replies[2]["result"]["content"][0]["text"])
        self.assertIn("ignoring OpenCode model", err)
        self.assertNotIn(OPENCODE_KEY, err)


if __name__ == "__main__":
    unittest.main()
