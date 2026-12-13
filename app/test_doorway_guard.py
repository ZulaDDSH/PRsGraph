"""Tests for the Doorway Guard, repo-wide Doorways audit, and shared-checkout fast-audit batch runner."""
import json
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import os

import doorway_audit
import doorway_guard as guard
import pr_review as pr


class DoorwayGuardRules(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(guard, "REPOS", ("example-org/example-repo",))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_applies_to_garden_engine_and_configured_repos(self):
        with mock.patch.object(guard, "REPOS", ()), mock.patch.dict(os.environ, {"DOORWAY_GUARD_REPOS": ""}):
            self.assertFalse(guard.applies("example-org/example-repo"))
            self.assertFalse(guard.applies("example-org/Other"))
        with mock.patch.object(guard, "REPOS", ()), mock.patch.dict(os.environ, {"DOORWAY_GUARD_REPOS": "example-org/example-repo"}):
            self.assertTrue(guard.applies("example-org/example-repo"))
        with mock.patch.object(guard, "REPOS", ("example-org/example-repo",)), mock.patch.dict(os.environ, {"DOORWAY_GUARD_REPOS": ""}):
            self.assertTrue(guard.applies("example-org/example-repo"))
        self.assertFalse(guard.applies("example-org/Other"))
        cfg = {"enabled": True, "rules": [{"id": "r", "pattern": None}]}
        self.assertTrue(guard.applies("example-org/Other", cfg))

    def test_flags_direct_radicle_env_outside_adapters(self):
        code = "var rec = source.Environment.Winner(key);\n"
        hits = guard.scan_lines("opencw/scripts/Actors/NpcTest.cs", [(10, code)], full_text=code)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["category"], "direct-radicle-env")
        self.assertIn("IRecordReader", hits[0]["replacement"])

    def test_allows_doorway_adapter_classes_like_pr_3777(self):
        full = "public sealed class RadicleFurnitureRecords : IFurnitureRecords {\n  public bool Exists(FormKey key) => _source.Environment.Winner(key) is not null;\n}\n"
        hits = guard.scan_lines("opencw/OpenCw.Simulation/Furniture/FurnitureRecordQueries.cs", [(2, "  public bool Exists(FormKey key) => _source.Environment.Winner(key) is not null;")], full_text=full)
        self.assertEqual(hits, [])

    def test_allows_sanctioned_record_adapters(self):
        code = "var rec = _source.Environment.Winner(key);\n"
        for path in (
            "opencw/Services/Assets/Records/RecordSource.cs",
            "opencw/OpenCw.Simulation/Records/RadicleRecordReader.cs",
            "opencw/Services/Gameplay/Interaction/PlayRecordAccess.cs",
            "opencw/OpenCw.Editor/EditorRadicleGateway.cs",
        ):
            self.assertEqual(guard.scan_lines(path, [(5, code)], full_text=code), [], path)

    def test_flags_unlocked_gameloader_read(self):
        code = "var rec = GameLoader.Records.Environment.Winner(key);\n"
        hits = guard.scan_lines("opencw/scripts/Interaction/DoorTest.cs", [(12, code)], full_text=code)
        cats = {h["category"] for h in hits}
        self.assertIn("unlocked-gameloader-read", cats)
        self.assertIn("direct-radicle-env", cats)

    def test_flags_direct_asset_doorway_bypasses(self):
        cases = [
            ("opencw/scripts/Foo.cs", 'using var a = Ba2Archive.Open(path);'),
            ("opencw/scripts/Foo.cs", 'var files = Directory.GetFiles(dir, "*.ba2");'),
            ("opencw/scripts/Foo.cs", 'var name = "Fallout4 - Textures1.ba2";'),
            ("opencw/scripts/Foo.cs", 'var env = RadicleEnvironment.Load(dir);'),
            ("opencw/scripts/Foo.cs", '[DllImport("radicle.dll")]'),
        ]
        for path, line in cases:
            hits = guard.scan_lines(path, [(7, line)], full_text=line)
            self.assertTrue(any(h["category"] == "direct-asset-doorway-bypass" for h in hits), line)

    def test_flags_core_service_bypass(self):
        hits = guard.scan_lines("opencw/OpenCw.Core/Combat/Helper.cs", [(1, "using Godot;")], full_text="using Godot;\n")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["category"], "core-service-bypass")

    def test_analyze_pr_and_status_for(self):
        diff = (
            "diff --git a/opencw/scripts/Actors/Bad.cs b/opencw/scripts/Actors/Bad.cs\n"
            "+++ b/opencw/scripts/Actors/Bad.cs\n"
            "@@ -1,0 +1,2 @@\n"
            "+var r = GameLoader.Records;\n"
            "+var w = env.Environment.Winner(k);\n"
        )
        rep = guard.analyze_pr("example-org/example-repo", diff)
        self.assertTrue(rep["applies"])
        self.assertEqual(len(rep["violations"]), 2)
        state, desc = guard.status_for(rep)
        self.assertEqual(state, "failure")
        self.assertIn("doorway", desc.lower())
        block = guard.prompt_block("example-org/example-repo", rep)
        self.assertIn("<doorway_guard>", block)
        self.assertIn("</doorway_guard>", block)


class DoorwayAuditAndRoutes(unittest.TestCase):
    def test_audit_scans_repo_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "opencw" / "scripts" / "Bad.cs"
            bad.parent.mkdir(parents=True)
            bad.write_text("class Bad { void F() { var x = GameLoader.Records; } }\n", encoding="utf-8")
            saved = []
            report = {"repo": "example-org/example-repo", "scope": "", "status": "running", "findings": []}
            doorway_audit.audit(root, report, saved.append)
            self.assertEqual(report["files_scanned"], 1)
            self.assertEqual(len(report["findings"]), 1)
            self.assertEqual(report["findings"][0]["category"], "unlocked-gameloader-read")

    def test_routes_policy_and_mcp_tool(self):
        self.assertIn("/review/api/doorway-audit", doorway_audit.ROUTES)
        self.assertIn("/review/api/doorway-audit", doorway_audit.POST_ROUTES)
        self.assertIn("/review/api/audits/run-all", doorway_audit.POST_ROUTES)
        self.assertIn("work/doorway-audit/**", pr.STATE_DENY)
        self.assertIn("/review/api/doorway-audit", pr.ROUTE_POLICY)
        self.assertIn("/review/api/audits/run-all", pr.ROUTE_POLICY)
        self.assertIn("/review/api/audits/export", pr.ROUTE_POLICY)
        import mcp_codegraph
        import mcp_review
        names = [t["name"] for t in mcp_codegraph.TOOLS]
        self.assertIn("codegraph_doorway_audit", names)
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "done"}}) as api:
            mcp_codegraph.doorway_audit({"repo": "o/a", "scope": "opencw", "start": True})
            api.assert_called_once_with("POST", "/review/api/doorway-audit", {"repo": "o/a", "scope": "opencw"})
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "done"}}) as api:
            mcp_codegraph.doorway_audit({"repo": "o/a"})
            api.assert_called_once_with("GET", "/review/api/doorway-audit?repo=o%2Fa")

    def test_post_route_and_run_all_route_start_cleanly(self):
        self.addCleanup(doorway_audit.RUNNING.clear)
        self.addCleanup(doorway_audit.BATCH_RUNNING.clear)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pr, "DATA", Path(tmp)), \
                mock.patch.object(pr, "REPOS", ["o/a"]), \
                mock.patch.object(pr, "checkout_refusal", return_value=None), \
                mock.patch.object(doorway_audit.threading, "Thread"):
            code, body = doorway_audit.post_route({"repo": "o/a", "scope": "opencw/", "_user": "nomad"})
            self.assertEqual(code, 200)
            self.assertEqual(body["report"]["status"], "running")
            doorway_audit.RUNNING.clear()
            code2, body2 = doorway_audit.run_all_route({"repo": "o/a", "scope": "", "_user": "nomad"})
            self.assertEqual(code2, 200)
            self.assertEqual(set(body2["reports"]), {"radicle", "doorways", "fo4ide", "boundaries", "spaghetti"})
            doorway_audit.radicle_audit.RUNNING.clear()
            doorway_audit.api_boundary_audit.RUNNING.clear()
            doorway_audit.spaghetti_audit.RUNNING.clear()

    def test_render_markdown_single_and_all_suites(self):
        fake = {
            "repo": "o/a", "scope": "opencw", "status": "done", "sha": "abcdef1234567890", "files_scanned": 3,
            "findings": [
                {"path": "opencw/scripts/A.cs", "line": 10, "category": "direct-radicle-env", "explanation": "Calls Environment.Winner", "replacement": "Use IRecordReader"},
                {"path": "opencw/scripts/B.cs", "line": 20, "category": "unlocked-gameloader-read", "explanation": "Reads GameLoader.Records", "replacement": "Use PlayRecordAccess"},
            ],
        }
        with mock.patch.object(doorway_audit, "load", return_value=fake), \
                mock.patch.object(doorway_audit.radicle_audit, "load", return_value=None), \
                mock.patch.object(doorway_audit.api_boundary_audit, "load", return_value=None), \
                mock.patch.object(doorway_audit.spaghetti_audit, "load", return_value=None), \
                mock.patch.object(doorway_audit.oneoff_audit, "load", return_value=None):
            md = doorway_audit.render_markdown("o/a", suite="doorways")
            self.assertIn("# Doorways Audit — o/a", md)
            self.assertIn("`opencw/scripts/A.cs:10`", md)
            self.assertIn("`opencw/scripts/B.cs:20`", md)
            filtered = doorway_audit.render_markdown("o/a", suite="doorways", cat="direct-radicle-env")
            self.assertIn("`opencw/scripts/A.cs:10`", filtered)
            self.assertNotIn("`opencw/scripts/B.cs:20`", filtered)
            combined = doorway_audit.render_markdown("o/a", suite="all")
            self.assertIn("# Repository Audit Report — o/a", combined)
            self.assertIn("## Doorways", combined)
            self.assertIn("## Radicle real data", combined)

    def test_publish_uses_gh_write(self):
        guard.PUBLISHED.clear()
        calls = []
        fake_pr = types.SimpleNamespace(
            configured=lambda: {"github": True},
            PUBLIC_URL="https://example.test",
            gh_write=lambda method, path, payload: calls.append((method, path, payload)),
            trim=lambda d: None,
        )
        with mock.patch.object(guard, "PR", fake_pr):
            res = guard.publish("o/a", 42, "abc123456789", {"applies": True, "blocking_reasons": []})
        self.assertEqual(res, ("success", "No doorway bypasses detected"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "POST")
        self.assertEqual(calls[0][1], "/repos/o/a/statuses/abc123456789")
        self.assertEqual(calls[0][2]["context"], guard.STATUS)
        self.assertEqual(calls[0][2]["state"], "success")

    def test_checkpoint_save_and_clear_do_not_deadlock_with_file_lock(self):
        import reviewer
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lock = threading.RLock()
            errors = []

            def fake_write_json(path, data):
                with lock:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(data), encoding="utf-8")

            fake_pr = types.SimpleNamespace(
                DATA=base,
                FILE_LOCK=lock,
                repos=types.SimpleNamespace(folder=lambda root, repo: root / repo.replace("/", "__")),
                write_json=fake_write_json,
                read_json=lambda p: json.loads(p.read_text(encoding="utf-8")) if p.exists() else None,
            )
            with mock.patch.object(reviewer, "PR", fake_pr):
                def saver():
                    try:
                        for i in range(40):
                            reviewer._save_checkpoint_part("o/a", 1, "abc123456789", "ember_1_1", "medium", 2, i % 2, "h", ("ok", None, False, None, True))
                    except Exception as exc:
                        errors.append(exc)

                def clearer():
                    try:
                        for _ in range(40):
                            with lock:
                                reviewer._clear_checkpoint("o/a", 1, "abc123456789", "ember_1_1")
                    except Exception as exc:
                        errors.append(exc)

                t1 = threading.Thread(target=saver)
                t2 = threading.Thread(target=clearer)
                t1.start()
                t2.start()
                t1.join(timeout=5)
                t2.join(timeout=5)
                self.assertFalse(t1.is_alive())
                self.assertFalse(t2.is_alive())
                self.assertEqual(errors, [])

    def test_manual_envlifetime_lock_is_distinguished_from_unlocked_read(self):
        locked_src = (
            "public static void Read() {\n"
            "    if (!GameLoader.EnvLifetime.TryEnterReadLock()) return;\n"
            "    try { var r = GameLoader.Records; }\n"
            "    finally { GameLoader.EnvLifetime.ExitReadLock(); }\n"
            "}\n"
        )
        hits = guard.scan_lines("opencw/scripts/Foo.cs", list(enumerate(locked_src.splitlines(), 1)), full_text=locked_src)
        cats = {h["category"] for h in hits}
        self.assertEqual(cats, {"manual-gameloader-lock"})

        unlocked_src = "public static void Read() { var r = GameLoader.Records; }\n"
        hits2 = guard.scan_lines("opencw/scripts/Bar.cs", list(enumerate(unlocked_src.splitlines(), 1)), full_text=unlocked_src)
        self.assertEqual([h["category"] for h in hits2], ["unlocked-gameloader-read"])

        commented_src = "// GameLoader.EnvLifetime.TryEnterReadLock();\nvar r = GameLoader.Records;\n"
        hits3 = guard.scan_lines("opencw/scripts/Baz.cs", list(enumerate(commented_src.splitlines(), 1)), full_text=commented_src)
        self.assertEqual([h["category"] for h in hits3], ["unlocked-gameloader-read"])


if __name__ == "__main__":
    unittest.main()
