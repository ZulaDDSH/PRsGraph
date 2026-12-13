"""Paths under dot folders (.github, .tools) keep their leading dot."""
import contextlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

import codegraph_store
import flow_board
import opencode_context
import regression


class DotPaths(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, rel, text=""):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_csproj_references_into_a_dot_folder(self):
        self.write("App/App.csproj", '<Project><ItemGroup><ProjectReference Include="..\\.tools\\Gen\\Gen.csproj" /></ItemGroup></Project>')
        self.write(".tools/Gen/Gen.csproj", "<Project />")
        self.write(".tools/Other/Other.csproj", "<Project />")
        rules = codegraph_store.scan_csproj_boundaries(self.root)
        self.assertIn(".tools/Gen", rules["allowed"]["App"])
        self.assertFalse(codegraph_store.edge_allowed_by_projects("./.tools/Gen/g.cs", ".tools/Other/o.cs", rules))

    def test_compiler_edges_are_stored_with_the_dot(self):
        graph = "a" * 32
        file = self.root / "savedgraphs" / (graph + ".db")
        file.parent.mkdir()
        with contextlib.closing(sqlite3.connect(str(file))) as db:
            db.execute("CREATE TABLE files (path TEXT)")
            db.execute("CREATE TABLE nodes (id TEXT, file_path TEXT)")
            db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
            db.commit()

        class Pr:
            DATA = self.root

        edges = [["./.github/A.cs", ".tools/B.cs"], {"from": "/.x/C.cs", "to": ".\\.x\\D.cs"}]
        codegraph_store.save_compiler_edges(Pr, "o/r", "abc", edges, graph_id=graph)
        with contextlib.closing(sqlite3.connect(str(file))) as db:
            rows = db.execute("SELECT source_file, target_file FROM pr_compiler_edges").fetchall()
        self.assertEqual(rows, [(".github/A.cs", ".tools/B.cs"), (".x/C.cs", ".x/D.cs")])

    def test_regression_changed_files_keep_the_dot(self):
        diff = "diff --git a/.github/scripts/x.py b/.github/scripts/x.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"
        self.assertEqual(regression.analyze_diff(diff)["changed_files"], [".github/scripts/x.py"])

    def test_context_lists_the_dot_folder(self):
        self.write(".github/workflows/ci.yml")
        out = opencode_context._folder_listings(self.root, [".github/workflows/ci.yml"], 4000)
        self.assertIn("`.github/workflows/`: ci.yml", out)

    def test_context_follows_imports_inside_a_dot_folder(self):
        self.write(".github/scripts/main.js")
        self.write(".github/scripts/helper.js")
        diff = (
            "diff --git a/.github/scripts/main.js b/.github/scripts/main.js\n@@ -0,0 +1,2 @@\n"
            "+import x from './helper.js'\n+// run .github/scripts/main.js\n"
        )
        found = opencode_context._discover_referenced_files(self.root, diff, [".github/scripts/main.js"])
        self.assertEqual([name for name, _ in found], [".github/scripts/helper.js"])

    def test_missing_file_claim_is_checked_next_to_a_dot_folder_finding(self):
        self.write(".github/scripts/helper.js")
        finding = {"path": ".github/scripts/main.js", "title": "`helper.js` does not exist"}
        self.assertTrue(opencode_context._claims_existing_file_missing(finding, "", str(self.root)))

    def test_flow_board_adds_and_removes_a_dot_folder(self):
        self.addCleanup(setattr, flow_board, "DATA_FILE", flow_board.DATA_FILE)
        flow_board.DATA_FILE = self.root / "flow-board.json"
        self.assertEqual(flow_board.add_folder("g1", "./.github/workflows/")["folders"], [".github/workflows"])
        self.assertTrue(flow_board.remove_folder("g1", ".github/workflows"))
        for bad in ("..", "../..", "..."):
            with self.assertRaises(ValueError):
                flow_board.add_folder("g1", bad)

    def test_flow_board_shows_dot_folders(self):
        folders = flow_board._extract_folders(raw_folders=[".github/workflows", "./.config/", "(src/app)."], note="see `.devcontainer/a/b.json`")
        self.assertEqual(folders, [".github/workflows", ".config", "src/app", ".devcontainer/a"])

    def test_flow_board_reads_a_bare_dot_path_in_a_note(self):
        folders = flow_board._extract_folders(raw_folders=[".github/workflows"], note="see .github/workflows/ci.yml and (src/a/b.py)")
        self.assertEqual(folders, [".github/workflows", "src/a"])


if __name__ == "__main__":
    unittest.main()
