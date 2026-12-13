"""Unit tests for app/mission_control.py."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

import mission_control as mc


class MissionControlTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mc-test-")
        self.tmp_dir = Path(self._tmp.name)
        self._orig_audit = mc.AUDIT_FILE
        self._orig_trash = mc.TRASH_FILE
        self._orig_data_dir = os.environ.get("DATA_DIR")
        self._orig_work_dir = os.environ.get("WORK_DIR")
        mc.AUDIT_FILE = None
        mc.TRASH_FILE = None
        os.environ["DATA_DIR"] = str(self.tmp_dir)
        os.environ.pop("WORK_DIR", None)

    def tearDown(self) -> None:
        mc.AUDIT_FILE = self._orig_audit
        mc.TRASH_FILE = self._orig_trash
        if self._orig_data_dir is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self._orig_data_dir
        if self._orig_work_dir is None:
            os.environ.pop("WORK_DIR", None)
        else:
            os.environ["WORK_DIR"] = self._orig_work_dir
        self._tmp.cleanup()

    # --- Audit Trail ---

    def test_audit_record_and_filters(self) -> None:
        e1 = mc.record_audit("alice", "mcp", "doc.edit", "docs/spec.md", "Updated spec", False, kind="doc", ts=1000.0)
        e2 = mc.record_audit("bob", "dashboard", "goal.delete", "goal:g1", "Deleted goal", True, kind="goal", ts=1010.0)
        e3 = mc.record_audit("alice", "dashboard", "pr.review", "repo#12", "Started review", False, ts=1020.0)

        self.assertTrue(e1["id"].startswith("aud_"))
        self.assertEqual(e2["refused"], True)

        all_items = mc.list_audit()
        self.assertEqual([x["id"] for x in all_items], [e3["id"], e2["id"], e1["id"]])

        alice_items = mc.list_audit(actor="ALICE")
        self.assertEqual(len(alice_items), 2)
        self.assertEqual([x["id"] for x in alice_items], [e3["id"], e1["id"]])

        dash_items = mc.list_audit(source="dashboard")
        self.assertEqual([x["id"] for x in dash_items], [e3["id"], e2["id"]])

        doc_items = mc.list_audit(kind="doc")
        self.assertEqual([x["id"] for x in doc_items], [e1["id"]])

        limited = mc.list_audit(limit=1)
        self.assertEqual(len(limited), 1)
        self.assertEqual(limited[0]["id"], e3["id"])

    def test_audit_ring_buffer_cap_500(self) -> None:
        for i in range(520):
            mc.record_audit(f"user{i % 5}", "mcp", "tool.call", f"target/{i}", f"msg {i}", ts=1000.0 + i)
        items = mc.list_audit(limit=500)
        self.assertEqual(len(items), 500)
        self.assertEqual(items[0]["target"], "target/519")
        self.assertEqual(items[-1]["target"], "target/20")

    def test_audit_corrupt_file_recovery(self) -> None:
        (self.tmp_dir / "audit_trail.json").write_text("{not valid json", encoding="utf-8")
        self.assertEqual(mc.list_audit(), [])
        entry = mc.record_audit("alice", "mcp", "ping", "sys", "ok")
        self.assertEqual(len(mc.list_audit()), 1)
        self.assertEqual(mc.list_audit()[0]["id"], entry["id"])

    # --- Trash Bin ---

    def test_trash_lifecycle_and_blobs(self) -> None:
        now = 1_700_000_000.0
        t_doc = mc.trash_item(
            "doc",
            "doc_42",
            "Architecture Spec",
            {"id": "doc_42", "name": "Architecture Spec"},
            deleted_by="example-owner",
            blob_bytes=b"# Architecture\nDetails here.",
            now=now,
        )
        t_goal = mc.trash_item(
            "goal",
            "g_9",
            "Ship Renderer",
            {"id": "g_9", "title": "Ship Renderer"},
            deleted_by="nomad",
            now=now + 60,
        )
        self.assertEqual(t_doc["expires_at"], now + 30 * 86400)
        self.assertTrue(t_doc["has_blob"])
        self.assertEqual(mc.get_trash_blob(t_doc["id"]), b"# Architecture\nDetails here.")

        listed = mc.list_trash(now=now + 86400)
        self.assertEqual([x["id"] for x in listed], [t_goal["id"], t_doc["id"]])
        self.assertEqual(listed[1]["days_remaining"], 29)

        only_docs = mc.list_trash(kind="doc", now=now + 86400)
        self.assertEqual([x["id"] for x in only_docs], [t_doc["id"]])

        fetched = mc.get_trash_item(t_doc["id"])
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["item_id"], "doc_42")

        removed = mc.remove_trash_item(t_doc["id"])
        self.assertIsNotNone(removed)
        self.assertIsNone(mc.get_trash_item(t_doc["id"]))
        self.assertIsNone(mc.get_trash_blob(t_doc["id"]))

    def test_trash_purge_expired(self) -> None:
        now = 1_700_000_000.0
        old_item = mc.trash_item("doc", "old1", "Old Doc", {"id": "old1"}, blob_bytes="old", now=now - 31 * 86400)
        fresh_item = mc.trash_item("codegraph", "cg1", "Main Graph", {"id": "cg1"}, now=now - 5 * 86400)

        # list_trash hides expired items
        visible = mc.list_trash(now=now)
        self.assertEqual([x["id"] for x in visible], [fresh_item["id"]])

        purged = mc.purge_expired(now=now)
        self.assertEqual(purged, 1)
        self.assertIsNone(mc.get_trash_item(old_item["id"]))
        self.assertIsNone(mc.get_trash_blob(old_item["id"]))
        self.assertIsNotNone(mc.get_trash_item(fresh_item["id"]))

    def test_list_trash_purges_expired_items_and_blobs_at_most_once_an_hour(self) -> None:
        now = time.time()
        self.addCleanup(mc._LAST_PURGE.clear)
        mc._LAST_PURGE.clear()
        old = mc.trash_item("doc", "old1", "Old Doc", {"id": "old1"}, blob_bytes="old", now=now - 31 * 86400)
        fresh = mc.trash_item("codegraph", "cg1", "Main Graph", {"id": "cg1"}, now=now - 5 * 86400)
        self.assertEqual([x["id"] for x in mc.list_trash()], [fresh["id"]])
        self.assertIsNone(mc.get_trash_item(old["id"]))
        self.assertFalse(mc._blob_path_for(old["id"]).exists())
        old2 = mc.trash_item("doc", "old2", "Old Doc 2", {"id": "old2"}, now=now - 31 * 86400)
        mc.list_trash()
        self.assertIsNotNone(mc.get_trash_item(old2["id"]))

    def test_trash_validation_and_path_safety(self) -> None:
        with self.assertRaises(ValueError):
            mc.trash_item("invalid_kind", "1", "Bad", {})
        with self.assertRaises(ValueError):
            mc.trash_item("doc", "", "Missing ID", {})
        self.assertIsNone(mc.get_trash_item("../etc/passwd"))
        self.assertIsNone(mc.remove_trash_item("..\\secret"))
        self.assertIsNone(mc.get_trash_blob("../../evil"))

    def test_work_dir_fallback(self) -> None:
        os.environ.pop("DATA_DIR", None)
        work_sub = self.tmp_dir / "work_fallback"
        os.environ["WORK_DIR"] = str(work_sub)
        mc.trash_item("goal", "g1", "Fallback Goal", {"id": "g1"})
        self.assertTrue((work_sub / "trash.json").exists())

    # --- Collision Radar ---

    def test_collision_radar_file_subsystem_and_agent(self) -> None:
        now = 1_700_000_000.0
        prs = [
            {
                "repo": "org/example-repo",
                "number": 101,
                "title": "Camera shake",
                "author": "alice",
                "files": [
                    "src/OpenCw.Core/Rendering/Camera.cs",
                    "src/OpenCw.Core/Rendering/Viewport.cs",
                ],
            },
            {
                "repo": "org/example-repo",
                "number": 102,
                "title": "HDR lighting",
                "author": "bob",
                "changed_files": [
                    "src/OpenCw.Core/Rendering/Camera.cs",
                    "src/OpenCw.Core/Rendering/Lighting.cs",
                ],
            },
            {
                "repo": "org/example-repo",
                "number": 103,
                "title": "Audio mixer",
                "author": "carol",
                "files": [{"filename": "src/OpenCw.Core/Audio/Mixer.cs"}],
            },
        ]
        goals = [
            {
                "id": "g1",
                "title": "Audio overhaul in src/OpenCw.Core/Audio",
                "owner": "dave",
                "links": [],
            },
            {
                "id": "g2",
                "title": "Archived goal in src/OpenCw.Core/Audio",
                "owner": "eve",
                "archived": True,
                "links": [],
            },
        ]
        audit = [
            {
                "id": "a1",
                "ts": now - 1800,  # 30m ago
                "actor": "agent-worker",
                "source": "mcp",
                "action": "file.write",
                "target": "src/OpenCw.Core/Audio/Mixer.cs",
                "summary": "Patched mixer",
                "refused": False,
            },
            {
                "id": "a2",
                "ts": now - 8 * 3600,  # 8h ago -> outside 6h window
                "actor": "stale-agent",
                "source": "mcp",
                "action": "file.write",
                "target": "src/OpenCw.Core/Audio/Mixer.cs",
                "summary": "Old edit",
                "refused": False,
            },
            {
                "id": "a3",
                "ts": now - 600,  # refused -> ignored
                "actor": "blocked-agent",
                "source": "mcp",
                "action": "file.write",
                "target": "src/OpenCw.Core/Rendering/Camera.cs",
                "summary": "Refused edit",
                "refused": True,
            },
        ]

        res = mc.collision_radar(prs, goals, audit, now=now)
        collisions = res["collisions"]

        # Exact file collision between PR 101 and PR 102
        cam_hits = [c for c in collisions if c["kind"] == "file" and c["path"] == "src/OpenCw.Core/Rendering/Camera.cs"]
        self.assertEqual(len(cam_hits), 1)
        self.assertEqual(cam_hits[0]["severity"], "high")
        self.assertEqual(cam_hits[0]["actors"], ["alice", "bob"])

        # Subsystem collision on src/OpenCw.Core/Rendering (multiple distinct files)
        rend_sub = [c for c in collisions if c["kind"] == "subsystem" and c["path"] == "src/OpenCw.Core/Rendering"]
        self.assertEqual(len(rend_sub), 1)
        self.assertEqual(rend_sub[0]["severity"], "medium")

        # Agent exact file collision on Mixer.cs (PR 103 + agent-worker, stale & archived ignored)
        mixer_hits = [c for c in collisions if c["kind"] == "agent" and c["path"] == "src/OpenCw.Core/Audio/Mixer.cs"]
        self.assertEqual(len(mixer_hits), 1)
        self.assertEqual(mixer_hits[0]["severity"], "high")
        self.assertEqual(mixer_hits[0]["actors"], ["agent-worker", "carol"])

        # Audio subsystem involves PR 103 + Goal g1 + agent-worker
        audio_sub = [c for c in collisions if c["path"] == "src/OpenCw.Core/Audio"]
        self.assertEqual(len(audio_sub), 1)
        self.assertIn("dave", audio_sub[0]["actors"])
        self.assertNotIn("eve", audio_sub[0]["actors"])

        # Hot areas populated
        areas = [h["area"] for h in res["hot_areas"]]
        self.assertIn("src/OpenCw.Core/Rendering", areas)
        self.assertIn("src/OpenCw.Core/Audio", areas)
        self.assertEqual(res["summary"]["open_prs"], 3)
        self.assertEqual(res["summary"]["active_goals"], 1)
        self.assertEqual(res["summary"]["recent_audit"], 1)

    # --- Standup Digest ---

    def test_build_digest_stats_and_markdown(self) -> None:
        now = 1_700_000_000.0
        prs = [
            {"repo": "org/Repo", "number": 10, "title": "Ready PR", "author": "alice", "ready": True},
            {"repo": "org/Repo", "number": 11, "title": "WIP PR", "author": "bob", "draft": True},
        ]
        goals = [
            {
                "id": "g1",
                "title": "Active Goal",
                "owner": "alice",
                "segments": [{"id": "s1", "title": "Phase 1", "milestones": [{"id": "m1", "done": True}, {"id": "m2", "done": False}]}],
            },
            {
                "id": "g2",
                "title": "Completed Goal",
                "owner": "bob",
                "segments": [{"id": "s2", "title": "Ship", "milestones": [{"id": "m3", "done": True}]}],
            },
        ]
        health = {"status": "healthy", "queue_depth": 2}
        docs = [
            {"id": "d1", "name": "Runbook.md", "updated_at": now - 3600, "updated_by": "alice"},
            {"id": "d2", "name": "OldDoc.md", "updated_at": now - 72 * 3600},
        ]
        audit = [
            {"id": "a1", "ts": now - 1200, "actor": "alice", "source": "mcp", "action": "goal.check", "target": "g1", "summary": "Checked m1", "refused": False},
            {"id": "a2", "ts": now - 900, "actor": "bob", "source": "dashboard", "action": "trash.purge", "target": "tr_1", "summary": "Not owner", "refused": True},
            {"id": "a3", "ts": now - 100 * 3600, "actor": "carol", "source": "mcp", "action": "old", "target": "x", "summary": "Old", "refused": False},
        ]

        res = mc.build_digest(prs, goals, health, docs, audit, hours=24, now=now)
        self.assertEqual(
            res["stats"],
            {
                "open_prs": 2,
                "ready_prs": 1,
                "active_goals": 1,
                "done_goals": 1,
                "recent_docs": 1,
                "audit_events": 2,
            },
        )
        md = res["markdown"]
        self.assertIn("## Standup & Handoff Digest (Last 24h)", md)
        self.assertIn("**Repo #10** (READY)", md)
        self.assertIn("Active Goal — 1/2 (50%)", md)
        self.assertIn("Runbook.md", md)
        self.assertNotIn("OldDoc.md", md)
        self.assertIn("[REFUSED]", md)
        self.assertIn("### System Health", md)

    def test_the_standup_digest_carries_the_shift_report(self) -> None:
        shift = {
            "message_count": 4,
            "highlights": [{"name": "alice", "sender": "alice", "channel": "reviews", "text": "Merged #12"}],
            "contributors": [{"id": "alice", "name": "alice", "count": 4}],
            "tasks": {"done_recent": [{"title": "Ship"}], "in_progress": [{"title": "Docs", "status": "in_progress"}], "blocked": [], "todo": []},
            "overnight_summary": "Merged #12 overnight",
            "day_plan": "1. Ship the digest",
            "shift_hours": 12,
            "updated_by": "alice",
            "updated_at": 1_699_999_000,
        }
        res = mc.build_digest([], [], None, [], [], hours=24, now=1_700_000_000.0, shift=shift)
        md = res["markdown"]
        self.assertIn("### Shift Report", md)
        self.assertLess(md.index("### Shift Report"), md.index("### Pull Requests"))
        self.assertIn("Merged #12 overnight", md)
        self.assertIn("1. Ship the digest", md)
        self.assertIn("**alice** (#reviews): Merged #12", md)
        self.assertIn("**alice**: 4 message(s)", md)
        self.assertIn("Done in the window: 1 · In progress: 1 · Blocked: 0 · To do: 0", md)
        self.assertIn("`IN PROGRESS` Docs", md)
        self.assertEqual(res["shift"]["shift_hours"], 12)
        self.assertEqual(res["shift"]["overnight_summary"], "Merged #12 overnight")

    def test_a_digest_without_a_shift_report_says_so(self) -> None:
        res = mc.build_digest([], [], None, [], [], hours=24, now=1_700_000_000.0, shift={})
        md = res["markdown"]
        self.assertIn("No overnight summary written yet.", md)
        self.assertIn("No workday plan written yet.", md)
        self.assertNotIn("### Shift Report", mc.build_digest([], [], None, [], [], hours=24, now=1_700_000_000.0)["markdown"])

    def test_build_digest_empty_inputs(self) -> None:
        res = mc.build_digest([], [], None, [], [], hours=72, now=1_700_000_000.0)
        self.assertEqual(res["stats"]["open_prs"], 0)
        self.assertIn("Last 72h", res["markdown"])

    # --- Thread Safety ---

    def test_concurrent_audit_and_trash_writes(self) -> None:
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                for j in range(15):
                    mc.record_audit(f"t{idx}", "mcp", "op", f"p/{idx}/{j}", "ok")
                    mc.trash_item("goal", f"g_{idx}_{j}", f"Goal {idx}-{j}", {"i": idx, "j": j})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(mc.list_audit(limit=100)), 60)
        self.assertEqual(len(mc.list_trash()), 60)


if __name__ == "__main__":
    unittest.main()
