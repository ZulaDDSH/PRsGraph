"""Unit tests for app/flow_board.py (Owner-only Animated Progress Flow Board)."""
import tempfile
import unittest
from pathlib import Path

import dashboard
import flow_board


class FlowBoardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig = flow_board.DATA_FILE
        flow_board.DATA_FILE = Path(self.tmp.name) / "flow-board.json"
        self.addCleanup(setattr, flow_board, "DATA_FILE", self.orig)

    def test_pulses_custom_nodes_and_stage_graph(self):
        flow_board.record_pulse("director", dev="example-user", goal_id="g1", status="working", note="Auditing Wave 1", now=1000)
        flow_board.upsert_node("custom-1", "Deploy CI", dev="example-user", stage=1, progress=60, status="working", depends_on=["g1"], now=1000)
        goals = [
            {"id": "g1", "title": "Wave 1 [Owner: @example-user]", "segments": [{"id": "s1", "title": "A", "milestones": [{"id": "m1", "title": "Do it", "done": True}]}]},
            {"id": "g2", "title": "Wave 2", "owner": "dev-alex", "depends_on": ["g1"], "segments": [{"id": "s2", "title": "B", "milestones": [{"id": "m2", "title": "Next", "done": False}]}]},
        ]
        prs = [{"repo": "o/a", "number": 7, "title": "Fix", "author": "example-user", "checks": "success", "url": "https://github.com/o/a/pull/7"}]
        state = flow_board.get_board_state(goals, prs, now=1010)
        self.assertEqual(state["summary"]["live_pulses"], 1)
        self.assertEqual(state["summary"]["total_nodes"], 3)
        by_id = {n["id"]: n for n in state["nodes"]}
        self.assertEqual(by_id["g1"]["stage"], 0)
        self.assertEqual(by_id["g2"]["stage"], 1)
        self.assertTrue(any(e["from"] == "g1" and e["to"] == "g2" and e["kind"] == "done" for e in state["edges"]))
        self.assertTrue(flow_board.remove_node("custom-1"))

    def test_node_edge_crud_and_hide_goal(self):
        created = flow_board.create_node("Build Audio DSP", dev="example-user", stage=1, progress=20, status="working", now=2000)
        nid = created["id"]
        self.assertTrue(nid.startswith("node-"))
        patched = flow_board.update_node(nid, progress=85, status="done", note="DSP green", now=2010)
        self.assertEqual(patched["title"], "Build Audio DSP")
        self.assertEqual(patched["progress"], 85)
        self.assertEqual(patched["status"], "done")

        flow_board.add_edge("g1", nid, kind="active", label="feeds", now=2015)
        goals = [
            {"id": "g1", "title": "Core Engine", "owner": "example-user", "segments": []},
            {"id": "g2", "title": "Hidden Goal", "owner": "dev-alex", "segments": []},
        ]
        flow_board.hide_node("g2")
        st = flow_board.get_board_state(goals, [], now=2020)
        ids = {n["id"] for n in st["nodes"]}
        self.assertIn("g1", ids)
        self.assertIn(nid, ids)
        self.assertNotIn("g2", ids)
        self.assertIn("g2", st["hidden_ids"])
        self.assertTrue(any(e["from"] == "g1" and e["to"] == nid and e["kind"] == "active" for e in st["edges"]))

        self.assertTrue(flow_board.remove_edge("g1", nid))
        self.assertTrue(flow_board.unhide_node("g2"))
        self.assertTrue(flow_board.remove_node(nid))
        st2 = flow_board.get_board_state(goals, [], now=2030)
        self.assertIn("g2", {n["id"] for n in st2["nodes"]})
        self.assertNotIn(nid, {n["id"] for n in st2["nodes"]})

    def test_multi_graph_and_goal_descriptions(self):
        # Save a description on an auto-imported Goal node in main board
        flow_board.set_node_note("g1", "Core architecture note", board_id="main", now=3000)
        goals = [{"id": "g1", "title": "Core Engine", "owner": "example-user", "segments": []}]
        st_main = flow_board.get_board_state(goals, [], board_id="main", now=3010)
        self.assertEqual(st_main["nodes"][0]["note"], "Core architecture note")

        # Create a blank custom graph (include_goals=False)
        res = flow_board.dispatch_action({"action": "create_board", "name": "Audio Pipeline", "include_goals": False})
        bid = res["board"]["id"]
        self.assertTrue(any(b["id"] == bid for b in flow_board.list_boards()))
        flow_board.dispatch_action({"action": "create_node", "board": bid, "title": "Mixer Graph", "dev": "example-user", "note": "DSP stage 1"})
        st_custom = flow_board.get_board_state(goals, [], board_id=bid, now=3020)
        self.assertEqual(st_custom["board"]["id"], bid)
        self.assertEqual(len(st_custom["nodes"]), 1)
        self.assertEqual(st_custom["nodes"][0]["title"], "Mixer Graph")
        self.assertEqual(st_custom["nodes"][0]["note"], "DSP stage 1")

        # Archive & restore custom graph
        flow_board.dispatch_action({"action": "archive_board", "id": bid})
        self.assertTrue(next(b for b in flow_board.list_boards() if b["id"] == bid)["archived"])
        flow_board.dispatch_action({"action": "unarchive_board", "id": bid})
        self.assertFalse(next(b for b in flow_board.list_boards() if b["id"] == bid)["archived"])

        # Move node position & reset layout
        nid = st_custom["nodes"][0]["id"]
        flow_board.dispatch_action({"action": "move_node", "board": bid, "id": nid, "x": 420.5, "y": 180.0})
        st_moved = flow_board.get_board_state(goals, [], board_id=bid, now=3025)
        self.assertEqual(st_moved["positions"][nid], {"x": 420.5, "y": 180.0})
        flow_board.dispatch_action({"action": "set_positions", "board": bid, "positions": {nid: {"x": 28, "y": 40}}})
        st_org = flow_board.get_board_state(goals, [], board_id=bid, now=3027)
        self.assertEqual(st_org["positions"][nid], {"x": 28.0, "y": 40.0})
        flow_board.dispatch_action({"action": "reset_layout", "board": bid})
        st_reset = flow_board.get_board_state(goals, [], board_id=bid, now=3030)
        self.assertEqual(st_reset["positions"], {})

        # Share & revoke read-only share link
        sh = flow_board.dispatch_action({"action": "share_board", "id": bid})
        tok = sh["share_token"]
        self.assertTrue(len(tok) >= 16)
        self.assertEqual(flow_board.find_board_by_share_token(tok), bid)
        st_shared = flow_board.get_board_state(goals, [], board_id=bid, now=3032, shared_view=True)
        self.assertTrue(st_shared["shared_view"])
        self.assertEqual(len(st_shared["boards"]), 1)
        self.assertNotIn("share_token", st_shared["board"])
        flow_board.dispatch_action({"action": "unshare_board", "id": bid})
        self.assertIsNone(flow_board.find_board_by_share_token(tok))

        # Verify repo folder extraction from code_scope + note file paths
        flow_board.set_node_note("g1", "Touches `opencw/OpenCw.Services/QuestService.cs`", board_id="main", now=3035)
        goals_scoped = [{"id": "g1", "title": "Core Engine", "owner": "example-user", "code_scope": {"paths": ["opencw/OpenCw.Ui/Hud"]}, "segments": []}]
        st_f = flow_board.get_board_state(goals_scoped, [], board_id="main", now=3040)
        self.assertIn("opencw/OpenCw.Ui/Hud", st_f["nodes"][0]["folders"])
        self.assertIn("opencw/OpenCw.Services", st_f["nodes"][0]["folders"])

        # Attach & detach Docs Vault doc on a node
        flow_board.dispatch_action({"action": "attach_doc", "board": "main", "id": "g1", "doc_id": "doc-abc"})
        st_d = flow_board.get_board_state(goals_scoped, [], board_id="main", now=3045, docs=[{"id": "doc-abc", "name": "Architecture.md", "channel": "general", "url": "/review/api/chat/file/doc-abc"}])
        self.assertEqual(len(st_d["nodes"][0]["docs"]), 1)
        self.assertEqual(st_d["nodes"][0]["docs"][0]["name"], "Architecture.md")
        flow_board.dispatch_action({"action": "detach_doc", "board": "main", "id": "g1", "doc_id": "doc-abc"})
        st_d2 = flow_board.get_board_state(goals_scoped, [], board_id="main", now=3046, docs=[{"id": "doc-abc", "name": "Architecture.md"}])
        self.assertEqual(st_d2["nodes"][0]["docs"], [])

        # Add & remove explicit repo folder on a node
        flow_board.dispatch_action({"action": "add_folder", "board": "main", "id": "g1", "folder": "opencw/Pipeline"})
        st_af = flow_board.get_board_state(goals_scoped, [], board_id="main", now=3047)
        self.assertIn("opencw/Pipeline", st_af["nodes"][0]["folders"])
        flow_board.dispatch_action({"action": "remove_folder", "board": "main", "id": "g1", "folder": "opencw/Pipeline"})
        st_rf = flow_board.get_board_state(goals_scoped, [], board_id="main", now=3048)
        self.assertNotIn("opencw/Pipeline", st_rf["nodes"][0]["folders"])

        # Delete custom graph
        self.assertTrue(flow_board.delete_board(bid))
        self.assertFalse(any(b["id"] == bid for b in flow_board.list_boards()))

    def test_render_flow_html_has_valid_csp_and_full_width(self):
        html_doc = flow_board.render_flow_html()
        self.assertIn("max-width:none", html_doc)
        self.assertIn("animateMotion", html_doc)
        self.assertIn("Owner Only", html_doc)
        self.assertIn("'sha256-", dashboard.security_policy(html_doc))


if __name__ == "__main__":
    unittest.main()
