import unittest
from unittest import mock

import mcp_review
import mcp_server as server
from test_mcp_server import Env, call, data, text


class LearningMcpTools(Env):
    def test_permissions_split_read_only_and_owner_writes(self):
        member = server.Context("agent:worker-1", False, False, False)
        owner = server.Context("example-user", True, True, True)
        member_tools = {t["name"] for t in server.list_tools({}, member)["tools"]}
        owner_tools = {t["name"] for t in server.list_tools({}, owner)["tools"]}
        for ro in ("learning_overview", "learning_graph", "learning_data"):
            self.assertIn(ro, member_tools)
            self.assertIn(ro, owner_tools)
        for wr in ("learning_lesson_create", "learning_lesson_manage", "learning_settings_update"):
            self.assertNotIn(wr, member_tools)
            self.assertIn(wr, owner_tools)

    def test_learning_overview_graph_and_data(self):
        payload = {
            "repos": ["o/a"],
            "metrics": {"total": {"raised": 10, "fixed": 8}, "by_repo": {"o/a": {"raised": 10, "fixed": 8}}, "by_kind": {}, "by_severity": {}},
            "lessons": [{"id": "L1", "text": "Always check bounds", "status": "active", "repos": ["o/a"], "paths": []}],
            "fixed_examples": {"o/a": []},
            "capacity": {"max": 50, "count": 1, "archived": 0},
            "rules": {"o/a": {"path": ".pr-review/rules.md", "chars": 120}},
            "settings": {"votes": 3, "approval": False},
            "local_model": {"enabled": False},
        }
        with mock.patch.object(mcp_review, "api", return_value=payload):
            out = data(call("learning_overview", {"status": "active"}))
        self.assertEqual(out["lessons_total"], 1)
        self.assertEqual(out["lessons"][0]["id"], "L1")
        self.assertEqual(out["settings"]["votes"], 3)

        g_payload = {"scope": "", "scopes": [{"id": "", "label": "All"}], "counts": {"lessons": 1}, "summary": [{"text": "1 lesson", "node": "hub:lessons"}], "nodes": [{"id": "center"}], "edges": []}
        with mock.patch.object(mcp_review, "api", return_value=g_payload):
            g_out = data(call("learning_graph", {}))
            self.assertNotIn("nodes", g_out)
            g_full = data(call("learning_graph", {"include_nodes": True}))
            self.assertEqual(len(g_full["nodes"]), 1)

        with mock.patch.object(mcp_review, "api", return_value={"folder": ".pr-review/learning", "files": {"lessons.json": {"lines": 20}}}):
            d_out = data(call("learning_data", {}))
        self.assertIn("lessons.json", d_out["files"])

    def test_create_manage_and_settings_update(self):
        with mock.patch.object(mcp_review, "api", return_value={"lessons": [{"id": "L9", "text": "Use svgIcon()", "status": "active", "paths": ["app/frontend/**"]}]}) as api:
            created = data(call("learning_lesson_create", {"text": "Use svgIcon()", "paths": ["app/frontend/**"]}))
        api.assert_called_once_with("POST", "/review/api/learning", {"action": "add", "text": "Use svgIcon()", "paths": ["app/frontend/**"]})
        self.assertTrue(created["created"])
        self.assertEqual(created["lesson"]["id"], "L9")

        with mock.patch.object(mcp_review, "api", return_value={"lessons": [{"id": "L9", "text": "Updated", "status": "active"}]}) as api:
            edited = data(call("learning_lesson_manage", {"action": "edit", "id": "L9", "text": "Updated"}))
        self.assertEqual(edited["lesson"]["text"], "Updated")
        self.assertTrue(call("learning_lesson_manage", {"action": "delete"})["isError"])

        with mock.patch.object(mcp_review, "api", return_value={"settings": {"votes": 4, "approval": True}}) as api:
            upd = data(call("learning_settings_update", {"votes": 4, "approval": True}))
        api.assert_called_once_with("POST", "/review/api/learning", {"action": "settings", "votes": 4, "approval": True})
        self.assertEqual(upd["settings"]["votes"], 4)
        self.assertIn("at least one setting", text(call("learning_settings_update", {})))


if __name__ == "__main__":
    unittest.main()
