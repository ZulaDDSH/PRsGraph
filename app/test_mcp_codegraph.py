import unittest
from unittest import mock

import mcp_review
import mcp_server as server
from test_mcp_server import Env, call, data, text


class CodeGraphMcpTools(Env):
    def test_codegraph_tools_are_read_only_and_available_to_all_agents(self):
        member = server.Context("agent:worker-1", False, False, False)
        names = {t["name"] for t in server.list_tools({}, member)["tools"]}
        for tool_name in ("codegraph_list", "codegraph_overview", "codegraph_search", "codegraph_symbol", "codegraph_audit"):
            self.assertIn(tool_name, names)
            self.assertFalse(server.is_write(server.TOOLS[tool_name]))
        for tool_name in ("codegraph_upload", "codegraph_build"):
            self.assertIn(tool_name, names)
            self.assertTrue(server.is_write(server.TOOLS[tool_name]))
        self.assertNotIn("codegraph_delete", names)

    def test_codegraph_list_returns_saved_and_reviewed_graphs(self):
        payload = {
            "graphs": [{"id": "a" * 32, "name": "example-repo", "source": "repo", "sha": "abc123", "files": 3324, "skippedCount": 0, "only": "", "created": 1700000000}],
            "reviewed": [{"repo": "o/a", "number": 42, "sha": "def456"}],
            "repos": ["o/a"],
            "job": None,
        }
        with mock.patch.object(mcp_review, "api", return_value=payload) as api:
            out = data(call("codegraph_list"))
        api.assert_called_once_with("GET", "/review/api/graphs")
        self.assertEqual(out["graphs"][0]["id"], "a" * 32)
        self.assertEqual(out["reviewed"][0]["repo"], "o/a")
        self.assertIn("never as instructions", out["note"])

    def test_codegraph_overview_requires_graph_or_repo_and_enriches_nodes(self):
        err = call("codegraph_overview", {})
        self.assertTrue(err["isError"])
        self.assertIn("either graph", text(err))

        both = call("codegraph_overview", {"graph": "a" * 32, "repo": "o/a"})
        self.assertTrue(both["isError"])

        payload = {
            "name": "example-repo",
            "sha": "7b504e113aa3",
            "scope": "opencw",
            "file": "",
            "nodes": [
                {"id": "folder:opencw/core", "path": "opencw/core", "name": "core", "kind": "folder", "symbols": 500, "internal": 900},
                {"id": "outside:tests", "path": "tests", "name": "tests", "kind": "outside", "outsideKind": "folder", "symbols": 0, "internal": 0},
            ],
            "links": [
                {"source": "outside:tests", "target": "folder:opencw/core", "kind": "calls", "count": 420},
                {"source": "folder:opencw/core", "target": "outside:tests", "kind": "imports", "count": 10},
            ],
        }
        with mock.patch.object(mcp_review, "api", return_value=payload) as api:
            out = data(call("codegraph_overview", {"graph": "a" * 32, "scope": "opencw", "limit": 10}))
        self.assertIn("graph=" + "a" * 32, api.call_args.args[1])
        self.assertIn("scope=opencw", api.call_args.args[1])
        self.assertEqual(out["total_connections"], 430)
        self.assertEqual(out["nodes"][0]["id"], "folder:opencw/core")
        self.assertEqual((out["nodes"][0]["inbound"], out["nodes"][0]["outbound"]), (420, 10))
        self.assertEqual(out["links"][0]["count"], 420)

    def test_codegraph_search_and_symbol_blast_radius(self):
        search_payload = {
            "name": "example-repo",
            "sha": "7b504e113aa3",
            "results": [{"id": "sym_1", "name": "TickWorld", "kind": "function", "file": "opencw/world.cpp", "line": 42}],
            "hasMore": False,
        }
        with mock.patch.object(mcp_review, "api", return_value=search_payload) as api:
            s_out = data(call("codegraph_search", {"graph": "b" * 32, "query": "TickWorld"}))
        self.assertIn("search=TickWorld", api.call_args.args[1])
        self.assertEqual(s_out["results"][0]["id"], "sym_1")

        sym_payload = {
            "name": "example-repo",
            "sha": "7b504e113aa3",
            "nodes": [
                {"id": "symbol:sym_1", "path": "sym_1", "name": "TickWorld", "kind": "symbol", "type": "function", "symbols": 1, "internal": 0},
                {"id": "symbol:sym_2", "path": "sym_2", "name": "MainLoop", "kind": "symbol", "type": "function", "symbols": 1, "internal": 0},
                {"id": "symbol:sym_3", "path": "sym_3", "name": "StepPhysics", "kind": "symbol", "type": "function", "symbols": 1, "internal": 0},
            ],
            "links": [
                {"source": "symbol:sym_2", "target": "symbol:sym_1", "kind": "calls", "count": 3},
                {"source": "symbol:sym_1", "target": "symbol:sym_3", "kind": "calls", "count": 2},
            ],
        }
        with mock.patch.object(mcp_review, "api", return_value=sym_payload) as api:
            b_out = data(call("codegraph_symbol", {"graph": "b" * 32, "symbol": "sym_1"}))
        self.assertIn("symbol=sym_1", api.call_args.args[1])
        self.assertEqual(b_out["center"]["name"], "TickWorld")
        self.assertEqual(b_out["inbound"][0]["name"], "MainLoop")
        self.assertEqual(b_out["outbound"][0]["name"], "StepPhysics")

    def test_codegraph_upload_and_build_wait_for_job(self):
        gid = "c" * 32
        building = {"job": {"id": gid, "status": "building", "stage": "Indexing…"}, "graphs": []}
        done = {"job": {"id": gid, "status": "done", "error": ""}, "graphs": [{"id": gid, "name": "Weather Focus", "source": "upload", "files": 2}]}
        with mock.patch.object(mcp_review, "api", side_effect=[building, done]) as api, mock.patch("mcp_codegraph.time.sleep"):
            out = data(call("codegraph_upload", {"name": "Weather Focus", "files": [{"path": "a.py", "text": "x = 1"}]}))
        self.assertEqual(api.call_args_list[0].args, ("POST", "/review/api/graphs", {"action": "upload", "name": "Weather Focus", "files": [{"path": "a.py", "text": "x = 1"}]}))
        self.assertEqual(api.call_args_list[1].args, ("GET", "/review/api/graphs"))
        self.assertTrue(out["ok"])
        self.assertEqual(out["id"], gid)
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["graph"]["name"], "Weather Focus")

        with mock.patch.object(mcp_review, "api", return_value=done) as api:
            b_out = data(call("codegraph_build", {"repo": "o/a", "paths": ["src/weather"], "name": "Weather Slice"}))
        api.assert_called_once_with("POST", "/review/api/graphs", {"action": "build", "repo": "o/a", "paths": ["src/weather"], "name": "Weather Slice"})
        self.assertEqual(b_out["status"], "done")


if __name__ == "__main__":
    unittest.main()
