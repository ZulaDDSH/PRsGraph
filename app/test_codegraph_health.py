import json
import tempfile
import threading
import unittest
from pathlib import Path

import codegraph_health
import codegraph_store


def _synthetic_summary():
    """Build a synthetic CodeGraph file summary with a 3-file cycle, 1-hop, 2-hop, and leaf files."""
    files = [
        "core/a.py",
        "core/b.py",
        "core/c.py",
        "api/handler.py",
        "api/auth.py",
        "web/router.py",
        "web/views.py",
        "util/log.py",
        "util/leaf.py",
    ]
    file_symbols = {
        "core/a.py": 95,   # god file + in cycle + hotspot
        "core/b.py": 30,
        "core/c.py": 25,
        "api/handler.py": 20,
        "api/auth.py": 18,
        "web/router.py": 15,
        "web/views.py": 12,
        "util/log.py": 10,
        "util/leaf.py": 5,
    }
    file_internal = {f: 2 for f in files}
    file_edges = [
        # 3-file cycle: core/a -> core/b -> core/c -> core/a, plus bidirectional core/a <-> core/b
        ("core/a.py", "core/b.py", "imports", 3),
        ("core/b.py", "core/a.py", "imports", 2),
        ("core/b.py", "core/c.py", "imports", 2),
        ("core/c.py", "core/a.py", "imports", 2),
        # 1-hop callers of core/a.py
        ("api/handler.py", "core/a.py", "imports", 4),
        ("api/auth.py", "core/a.py", "imports", 2),
        # 2-hop callers (depend on api/handler.py and api/auth.py)
        ("web/router.py", "api/handler.py", "imports", 3),
        ("web/views.py", "api/auth.py", "imports", 1),
        # Callee of core/a.py
        ("core/a.py", "util/log.py", "imports", 2),
        # Leaf file depends only on util/log.py (no callers)
        ("util/leaf.py", "util/log.py", "imports", 1),
    ]
    return {
        "files": files,
        "file_symbols": file_symbols,
        "file_internal": file_internal,
        "file_edges": file_edges,
    }


class TestCodegraphHealthHistory(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_health = codegraph_health.HEALTH_FILE
        codegraph_health.HEALTH_FILE = Path(self._tmp.name) / "codegraph-health.json"

    def tearDown(self):
        codegraph_health.HEALTH_FILE = self._orig_health
        self._tmp.cleanup()

    def test_record_from_audit_and_deltas(self):
        summary = _synthetic_summary()
        audit1 = codegraph_store.audit_from_summary(summary)
        snap1 = codegraph_health.record_snapshot(
            "g1", "org/repo", "Main", audit1, commit_sha="aaa111", ts=1000
        )
        self.assertEqual(snap1["repo"], "org/repo")
        self.assertEqual(snap1["files"], len(summary["files"]))
        self.assertGreaterEqual(snap1["spaghetti_clusters"], 1)
        self.assertGreaterEqual(snap1["bidirectional_pairs"], 1)
        self.assertGreaterEqual(snap1["hotspots"], 1)
        self.assertGreaterEqual(snap1["god_files"], 1)

        # Single snapshot -> zero deltas
        hist1 = codegraph_health.get_history(repo="org/repo")
        self.assertEqual(len(hist1["snapshots"]), 1)
        self.assertTrue(all(v == 0 for v in hist1["delta"].values()))

        # Second snapshot with improved counts
        audit2 = {
            "summary": {
                "files": 10,
                "edges": 14,
                "cycle_clusters": 0,
                "files_in_cycles": 0,
                "file_cycles": 0,
                "spaghetti_hotspots": 1,
                "god_files": 0,
                "orphan_files": 1,
            }
        }
        codegraph_health.record_snapshot(
            "g2", "org/repo", "Main", audit2, commit_sha="bbb222", ts=2000
        )
        hist2 = codegraph_health.get_history(repo="org/repo")
        self.assertEqual(len(hist2["snapshots"]), 2)
        self.assertEqual(hist2["delta"]["spaghetti_clusters"], -snap1["spaghetti_clusters"])
        self.assertEqual(hist2["delta"]["bidirectional_pairs"], -snap1["bidirectional_pairs"])
        self.assertEqual(hist2["delta"]["god_files"], -snap1["god_files"])
        self.assertEqual(hist2["delta"]["orphans"], 1 - snap1["orphans"])

    def test_dedup_identical_sha_and_counts(self):
        audit = {
            "summary": {
                "files": 5,
                "edges": 8,
                "cycle_clusters": 1,
                "files_in_cycles": 3,
                "file_cycles": 1,
                "spaghetti_hotspots": 2,
                "god_files": 1,
                "orphan_files": 0,
            }
        }
        codegraph_health.record_snapshot("g1", "org/r", "R", audit, commit_sha="same", ts=100)
        codegraph_health.record_snapshot("g1", "org/r", "R", audit, commit_sha="same", ts=200)
        hist = codegraph_health.get_history(repo="org/r")
        self.assertEqual(len(hist["snapshots"]), 1)
        self.assertEqual(hist["snapshots"][0]["ts"], 100)

        # Different SHA with identical counts IS recorded
        codegraph_health.record_snapshot("g2", "org/r", "R", audit, commit_sha="diff", ts=300)
        hist = codegraph_health.get_history(repo="org/r")
        self.assertEqual(len(hist["snapshots"]), 2)

        # Same SHA with different counts IS recorded
        audit_changed = {"summary": dict(audit["summary"], spaghetti_hotspots=4)}
        codegraph_health.record_snapshot("g3", "org/r", "R", audit_changed, commit_sha="diff", ts=400)
        hist = codegraph_health.get_history(repo="org/r")
        self.assertEqual(len(hist["snapshots"]), 3)

    def test_cap_at_120_snapshots_and_limit(self):
        for i in range(135):
            audit = {"summary": {"files": i + 1, "spaghetti_hotspots": i % 5}}
            codegraph_health.record_snapshot(
                f"g{i}", "org/cap", "Cap", audit, commit_sha=f"sha-{i}", ts=1000 + i
            )
        raw = json.loads(codegraph_health.HEALTH_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(raw["repos"]["org/cap"]), 120)
        self.assertEqual(raw["repos"]["org/cap"][0]["commit_sha"], "sha-15")
        self.assertEqual(raw["repos"]["org/cap"][-1]["commit_sha"], "sha-134")

        hist = codegraph_health.get_history(repo="org/cap", limit=10)
        self.assertEqual(len(hist["snapshots"]), 10)
        self.assertEqual(hist["snapshots"][0]["commit_sha"], "sha-125")

    def test_lookup_by_graph_id_and_unknown_repo(self):
        audit = {"summary": {"files": 4, "spaghetti_hotspots": 1}}
        codegraph_health.record_snapshot("gid-xyz", "org/alpha", "Alpha", audit, commit_sha="c1", ts=50)
        hist = codegraph_health.get_history(graph_id="gid-xyz")
        self.assertEqual(hist["repo"], "org/alpha")
        self.assertEqual(len(hist["snapshots"]), 1)

        missing = codegraph_health.get_history(repo="org/nope")
        self.assertEqual(missing["snapshots"], [])
        self.assertEqual(missing["delta"]["hotspots"], 0)

    def test_concurrent_writes(self):
        errors = []

        def worker(idx):
            try:
                for j in range(10):
                    codegraph_health.record_snapshot(
                        f"g-{idx}-{j}",
                        "org/conc",
                        "Conc",
                        {"summary": {"files": idx * 10 + j}},
                        commit_sha=f"sha-{idx}-{j}",
                        ts=idx * 100 + j,
                    )
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        hist = codegraph_health.get_history(repo="org/conc", limit=120)
        self.assertEqual(len(hist["snapshots"]), 40)


class TestPrBlastRadius(unittest.TestCase):
    def test_blast_radius_cycle_and_two_hop(self):
        summary = _synthetic_summary()
        res = codegraph_health.analyze_pr_blast_radius(
            summary,
            [r".\core\a.py", "README.md", "docs/notes.md"],
        )
        self.assertEqual(res["matched_files"], ["core/a.py"])
        self.assertEqual(res["unmatched_count"], 2)
        # Direct callers of core/a.py: api/auth.py, api/handler.py, core/b.py, core/c.py
        self.assertEqual(
            set(res["direct_callers"]),
            {"api/auth.py", "api/handler.py", "core/b.py", "core/c.py"},
        )
        # 2-hop dependents: web/router.py (via api/handler.py), web/views.py (via api/auth.py)
        self.assertEqual(res["two_hop_count"], 2)
        self.assertEqual(res["direct_callees"], ["core/b.py", "util/log.py"])
        self.assertIn("core/a.py", res["in_cycles"])
        self.assertIn("core/a.py", res["in_hotspots"])
        self.assertIn("core", res["affected_modules"])
        self.assertIn("api", res["affected_modules"])
        self.assertIn("web", res["affected_modules"])
        self.assertIn(res["risk"], ("high", "critical"))
        self.assertGreaterEqual(res["score"], 50)
        self.assertIn("core/a.py", res["focus_files"])
        self.assertTrue(res["summary"])

    def test_blast_radius_leaf_file_low_risk(self):
        summary = _synthetic_summary()
        res = codegraph_health.analyze_pr_blast_radius(summary, ["util/leaf.py"])
        self.assertEqual(res["matched_files"], ["util/leaf.py"])
        self.assertEqual(res["unmatched_count"], 0)
        self.assertEqual(res["direct_callers"], [])
        self.assertEqual(res["two_hop_count"], 0)
        self.assertEqual(res["in_cycles"], [])
        self.assertEqual(res["in_hotspots"], [])
        self.assertEqual(res["risk"], "low")
        self.assertLess(res["score"], 25)

    def test_blast_radius_unmatched_only(self):
        summary = _synthetic_summary()
        res = codegraph_health.analyze_pr_blast_radius(summary, ["docs/readme.md"])
        self.assertEqual(res["matched_files"], [])
        self.assertEqual(res["unmatched_count"], 1)
        self.assertEqual(res["score"], 0)
        self.assertEqual(res["risk"], "low")

    def test_blast_radius_nodes_links_format_and_suffix_match(self):
        graph = {
            "nodes": [
                {"id": "file:src/engine/core.ts", "path": "src/engine/core.ts", "kind": "file", "symbols": 20},
                {"id": "file:src/ui/panel.ts", "path": "src/ui/panel.ts", "kind": "file", "symbols": 10},
                {"id": "file:src/app/main.ts", "path": "src/app/main.ts", "kind": "file", "symbols": 8},
            ],
            "links": [
                {"source": "file:src/ui/panel.ts", "target": "file:src/engine/core.ts", "kind": "imports", "count": 2},
                {"source": "file:src/app/main.ts", "target": "file:src/ui/panel.ts", "kind": "imports", "count": 1},
            ],
        }
        res = codegraph_health.analyze_pr_blast_radius(graph, ["engine/core.ts"])
        self.assertEqual(res["matched_files"], ["src/engine/core.ts"])
        self.assertEqual(res["direct_callers"], ["src/ui/panel.ts"])
        self.assertEqual(res["two_hop_count"], 1)


class TestSummaryStreamsEdges(unittest.TestCase):
    def test_summary_never_loads_the_whole_edge_table(self):
        import sqlite3
        import codegraph_store as cg

        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE files (path TEXT)")
        db.execute("CREATE TABLE nodes (id TEXT, file_path TEXT, name TEXT)")
        db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
        db.executemany("INSERT INTO files VALUES (?)", [("a.cs",), ("b.cs",)])
        db.executemany("INSERT INTO nodes VALUES (?, ?, ?)", [("n1", "a.cs", "A"), ("n2", "b.cs", "B")])
        db.execute("INSERT INTO edges VALUES ('n1', 'n2', 'calls')")

        class Cursor:
            def __init__(self, cur, sql):
                self.cur, self.sql = cur, sql

            def __iter__(self):
                return iter(self.cur)

            def fetchall(self):
                assert "edges" not in self.sql, "edges must be streamed"
                return self.cur.fetchall()

            def fetchone(self):
                return self.cur.fetchone()

        class Db:
            def execute(self, sql, *args):
                return Cursor(db.execute(sql, *args), sql)

        summary = cg.build_file_summary(Db())
        self.assertEqual(summary["file_edges"], [("a.cs", "b.cs", "calls", 1)])


class TestAmbiguousCallFiltering(unittest.TestCase):
    def test_unique_calls_catch_real_csharp_loops_without_generic_name_noise(self):
        import sqlite3
        import codegraph_store as cg

        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE files (path TEXT)")
        db.execute("CREATE TABLE nodes (id TEXT, file_path TEXT, name TEXT)")
        db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
        files = [
            "scripts/QuestRunner.cs",
            "Services/QuestService.cs",
            "Audio/SoundBank.cs",
            "Weather/SkySystem.cs",
            "Flora/GrassPatch.cs",
        ]
        db.executemany("INSERT INTO files VALUES (?)", [(f,) for f in files])
        nodes = [
            ("n1", "scripts/QuestRunner.cs", "DispatchQuestTrigger"),
            ("n2", "Services/QuestService.cs", "ResolveQuestRegistry"),
            ("n3", "Audio/SoundBank.cs", "Load"),
            ("n4", "Weather/SkySystem.cs", "Load"),
            ("n5", "Flora/GrassPatch.cs", "Load"),
        ]
        db.executemany("INSERT INTO nodes VALUES (?, ?, ?)", nodes)
        edges = [
            ("n1", "n2", "calls"),
            ("n2", "n1", "calls"),
            ("n3", "n4", "calls"),
            ("n4", "n5", "calls"),
            ("n5", "n3", "calls"),
        ]
        db.executemany("INSERT INTO edges VALUES (?, ?, ?)", edges)

        summary = cg.build_file_summary(db)
        audit = cg.audit_from_summary(summary, filters={"structural_cycles": True, "skip_tests": False})
        pairs = {(c["a"], c["b"]) for c in audit["folder_cycles"]}
        self.assertTrue(("scripts", "Services") in pairs or ("Services", "scripts") in pairs, pairs)
        for a, b in pairs:
            self.assertNotIn("Audio", (a, b))
            self.assertNotIn("Weather", (a, b))
            self.assertNotIn("Flora", (a, b))

    def test_csproj_boundary_pruning_and_compiler_edges_override(self):
        import sqlite3
        import codegraph_store as cg

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "OpenCw.Navigation").mkdir()
            (root / "OpenCw.Physics").mkdir()
            (root / "example-repo").mkdir()
            (root / "OpenCw.Navigation" / "OpenCw.Navigation.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\"></Project>", encoding="utf-8")
            (root / "OpenCw.Physics" / "OpenCw.Physics.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\"></Project>", encoding="utf-8")
            (root / "example-repo" / "example-repo.csproj").write_text(
                "<Project><ItemGroup><ProjectReference Include=\"..\\OpenCw.Navigation\\OpenCw.Navigation.csproj\" /></ItemGroup></Project>",
                encoding="utf-8",
            )
            rules = cg.scan_csproj_boundaries(root)
            self.assertTrue(cg.edge_allowed_by_projects("example-repo/Main.cs", "OpenCw.Navigation/Nav.cs", rules))
            self.assertFalse(cg.edge_allowed_by_projects("OpenCw.Navigation/Nav.cs", "OpenCw.Physics/Phys.cs", rules))
            self.assertFalse(cg.edge_allowed_by_projects("OpenCw.Physics/Phys.cs", "OpenCw.Navigation/Nav.cs", rules))

            # Build DB with impossible cross-project calls + verify pruning
            db_path = root / "savedgraphs" / ("a" * 32 + ".db")
            db_path.parent.mkdir(parents=True)
            db = sqlite3.connect(str(db_path))
            db.execute("CREATE TABLE files (path TEXT)")
            db.execute("CREATE TABLE nodes (id TEXT, file_path TEXT, name TEXT)")
            db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
            db.executemany("INSERT INTO files VALUES (?)", [("OpenCw.Navigation/Nav.cs",), ("OpenCw.Physics/Phys.cs",), ("example-repo/Main.cs",)])
            db.executemany("INSERT INTO nodes VALUES (?, ?, ?)", [
                ("n1", "OpenCw.Navigation/Nav.cs", "ComputeNavMesh"),
                ("n2", "OpenCw.Physics/Phys.cs", "StepRigidBody"),
                ("n3", "example-repo/Main.cs", "BootWorld"),
            ])
            db.executemany("INSERT INTO edges VALUES (?, ?, ?)", [
                ("n1", "n2", "calls"),
                ("n2", "n1", "calls"),
                ("n3", "n1", "calls"),
            ])
            db.commit()
            s = cg.build_file_summary(db, project_rules=rules)
            self.assertEqual(s["pruned_by_csproj"], 2)
            self.assertEqual(len(s["file_edges"]), 1)
            self.assertEqual(s["file_edges"][0][:2], ("example-repo/Main.cs", "OpenCw.Navigation/Nav.cs"))
            db.close()

            # Now attach Roslyn compiler edges and verify compiler_verified overrides static .cs edges
            class DummyPr:
                DATA = root
            res = cg.save_compiler_edges(DummyPr, "o/r", "abc123", [["example-repo/Main.cs", "OpenCw.Navigation/Nav.cs", 5]], graph_id="a" * 32)
            self.assertTrue(res["ok"])
            import contextlib
            with contextlib.closing(sqlite3.connect(str(db_path))) as db2:
                s2 = cg.load_file_summary(db2)
            self.assertTrue(s2["compiler_verified"])
            self.assertEqual(s2["compiler_edges_count"], 1)
            self.assertEqual(s2["file_edges"], [("example-repo/Main.cs", "OpenCw.Navigation/Nav.cs", "compiler_ref", 5)])

    def test_interface_polymorphic_calls_and_namespace_imports_do_not_create_false_cycles(self):
        import sqlite3
        import codegraph_store as cg
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE files (path TEXT)")
        db.execute("CREATE TABLE nodes (id TEXT, file_path TEXT, name TEXT, kind TEXT, qualified_name TEXT)")
        db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
        db.executemany("INSERT INTO files VALUES (?)", [
            ("src/Contracts/IEnvFrame.cs",),
            ("src/Lighting/EnvController.cs",),
            ("src/Papyrus/WrongNs.cs",),
        ])
        db.executemany("INSERT INTO nodes VALUES (?, ?, ?, ?, ?)", [
            ("iface", "src/Contracts/IEnvFrame.cs", "IEnvFrame", "interface", "App::IEnvFrame"),
            ("iface_m", "src/Contracts/IEnvFrame.cs", "MarkStructureDirty", "method", "App::IEnvFrame::MarkStructureDirty"),
            ("caller_m", "src/Contracts/IEnvFrame.cs", "NotifyFrame", "method", "App::FrameHelper::NotifyFrame"),
            ("cls", "src/Lighting/EnvController.cs", "EnvController", "class", "App::EnvController"),
            ("cls_m", "src/Lighting/EnvController.cs", "MarkStructureDirty", "method", "App::EnvController::MarkStructureDirty"),
            ("wrong_ns", "src/Papyrus/WrongNs.cs", "App.Lighting", "namespace", "App.Lighting"),
            ("lighting_file", "src/Lighting/EnvController.cs", "EnvController.cs", "file", "src/Lighting/EnvController.cs"),
        ])
        db.executemany("INSERT INTO edges VALUES (?, ?, ?)", [
            ("iface", "iface_m", "contains"),
            ("cls", "cls_m", "contains"),
            ("cls", "iface", "implements"),
            # Polymorphic call back from interface file to implementer (no direct type ref!)
            ("caller_m", "cls_m", "calls"),
            # Bogus C# `using App.Lighting;` landing on WrongNs.cs in Papyrus folder
            ("lighting_file", "wrong_ns", "imports"),
        ])
        db.commit()

        summary = cg.build_file_summary(db)
        self.assertEqual(summary["pruned_iface_calls"], 1)
        self.assertEqual(summary["pruned_namespace_imports"], 1)
        # Only the genuine `implements` edge remains
        self.assertEqual(
            summary["file_edges"],
            [("src/Lighting/EnvController.cs", "src/Contracts/IEnvFrame.cs", "implements", 1)],
        )
        audit = cg.audit_from_summary(summary)
        self.assertEqual(audit["summary"]["file_cycles"], 0)
        self.assertEqual(audit["summary"]["folder_cycles"], 0)
        db.close()


if __name__ == "__main__":
    unittest.main()
