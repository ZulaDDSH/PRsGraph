"""Unit tests for re_library.py and mcp_re.py."""
import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mcp_re
import memory_brain
import re_library


class ReLibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "re-docs"
        self.data = Path(self.tmp.name) / "work"
        (self.root / "02 - Landscape and Terrain").mkdir(parents=True)
        (self.root / "06 - Runtime and Engine").mkdir(parents=True)
        self.data.mkdir(parents=True)

        (self.root / "02 - Landscape and Terrain" / "41-LAND-LAYOUT.md").write_text(
            "# LAND Record Layout\n\n"
            "class TESObjectLAND handles VNML and VHGT subrecords.\n"
            "TESObjectLAND::LoadRecord is at 0x140d44ba0 (FUN_140d44ba0).\n"
            + ("Extra terrain heightmap notes. " * 25),
            encoding="utf-8",
        )
        (self.root / "06 - Runtime and Engine" / "UVD-TOME-FUN_1418802d0.txt").write_text(
            "Decompile of FUN_1418802d0 at 0x1418802d0\n"
            "struct BSPrevisTome { uint32_t magic; };\n"
            "Calls TESObjectCELL::SaveRecord for VISI and PCMB chunks.\n"
            + ("Previs visibility tome layout details. " * 25),
            encoding="utf-8",
        )
        self._env = mock.patch.dict(os.environ, {"RE_DOCS_DIR": str(self.root), "DATA_DIR": str(self.data)})
        self._env.start()
        re_library.PR = None

    def tearDown(self):
        self._env.stop()
        self.tmp.cleanup()

    def test_index_search_symbols_read_and_pr_lookup(self):
        res = re_library.build_index(force=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["indexed"], 2)

        st = re_library.stats()
        self.assertTrue(st["available"])
        self.assertEqual(st["docs"], 2)
        self.assertGreaterEqual(st["by_kind"].get("function", 0), 3)
        self.assertGreaterEqual(st["by_kind"].get("class", 0), 2)
        self.assertGreaterEqual(st["by_kind"].get("record", 0), 2)

        # Symbol catalog filtering
        funs = re_library.list_symbols(kind="function", query="FUN_1418802d0")
        self.assertEqual(funs["total"], 1)
        self.assertEqual(funs["symbols"][0]["address"], "0x1418802d0")

        # Full-text search
        found = re_library.search("TESObjectLAND VNML")
        self.assertEqual(len(found["docs"]), 1)
        self.assertIn("41-LAND-LAYOUT.md", found["docs"][0]["rel_path"])

        # Safe doc read + traversal rejection
        doc = re_library.read_doc("02 - Landscape and Terrain/41-LAND-LAYOUT.md")
        self.assertIn("TESObjectLAND", doc["content"])
        self.assertGreaterEqual(len(doc["symbols"]), 3)
        with self.assertRaises(ValueError):
            re_library.read_doc("../work/re-library.sqlite")

        # PR context lookup
        pr_hits = re_library.search_for_pr(["src/landscape/land_loader.cpp"], title="Fix LAND VNML normals")
        self.assertTrue(any("41-LAND-LAYOUT.md" in h["rel_path"] for h in pr_hits))
        block = re_library.format_pr_context_block(pr_hits)
        self.assertIn("<re_library_context>", block)

        # Study batch skips studied paths
        b1 = re_library.pick_study_batch(studied_paths=[], limit=1)
        self.assertEqual(len(b1), 1)
        b2 = re_library.pick_study_batch(studied_paths=[b1[0]["rel_path"]], limit=2)
        self.assertEqual(len(b2), 1)
        self.assertNotEqual(b2[0]["rel_path"], b1[0]["rel_path"])

        # MCP wrappers
        self.assertEqual(mcp_re.tool_re_stats({})["docs"], 2)
        self.assertEqual(len(mcp_re.tool_re_search({"query": "BSPrevisTome"})["docs"]), 1)
        self.assertEqual(mcp_re.tool_re_symbols({"kind": "record", "query": "VISI"})["total"], 1)
        self.assertIn("VISI", mcp_re.tool_re_read_doc({"path": "06 - Runtime and Engine/UVD-TOME-FUN_1418802d0.txt"})["content"])

    def test_study_batch_still_finds_docs_after_the_first_600_are_studied(self):
        re_library.build_index(force=True)
        con = re_library._connect()
        try:
            con.executemany(
                "INSERT INTO docs (rel_path, category, title, ext, size, symbol_count) VALUES (?, '01 - Filler', 'filler', '.md', 500, 99)",
                [(f"01 - Filler/{n}.md", ) for n in range(650)],
            )
            con.commit()
        finally:
            con.close()
        studied = [f"01 - Filler/{n}.md" for n in range(650)]
        with mock.patch.object(re_library, "read_doc", side_effect=lambda rel, max_chars=0: {"rel_path": rel}):
            batch = re_library.pick_study_batch(studied_paths=studied, limit=3)
        self.assertEqual(len(batch), 2)
        self.assertTrue(all(not b["rel_path"].startswith("01 - Filler/") for b in batch))


class ReLibraryAccess(unittest.TestCase):
    def test_only_owners_read_the_library_over_http_or_mcp(self):
        importlib.import_module("test_pr_review")  # sets the environment pr_review needs at import
        import pr_review as pr
        self.assertIn("/review/api/re-library", pr.OWNER_READS)
        self.assertIn("/review/api/re-library", pr.OWNER_ROUTES)
        self.assertEqual({t["audience"] for t in mcp_re.TOOLS}, {"owner"})

    def test_members_do_not_see_brain_entries_distilled_from_re_docs(self):
        private = {"id": 1, "tags": [re_library.PRIVATE_TAG, "x"]}
        shown = {"id": 2, "tags": ["x"]}
        out = re_library.hide_from_members({"entries": [private, shown], "count": 2})
        self.assertEqual((out["entries"], out["count"]), ([shown], 1))
        self.assertEqual(re_library.hide_from_members({"entry": shown}), {"entry": shown})
        with self.assertRaises(ValueError):
            re_library.hide_from_members({"entry": private})
        with mock.patch("memory_brain.read_entry", return_value={"entry": private}):
            with self.assertRaises(ValueError):
                re_library.guard_entry(1)
        with mock.patch("memory_brain.read_entry", return_value={"entry": shown}):
            re_library.guard_entry(2)
        re_library.guard_entry(None)

    def test_entries_the_study_author_wrote_before_the_tag_existed_are_hidden_too(self):
        by_author = {"id": 1, "tags": ["x"], "created_by": "agent:deepseek-study"}
        by_tag = {"id": 2, "tags": ["deepseek-study"], "created_by": "someone"}
        shown = {"id": 3, "tags": ["x"], "created_by": "alice"}
        out = re_library.hide_from_members({"entries": [by_author, by_tag, shown], "count": 3})
        self.assertEqual((out["entries"], out["count"]), ([shown], 1))
        with self.assertRaises(ValueError):
            re_library.hide_from_members({"entry": by_author})

    def test_a_hidden_entry_and_a_missing_one_answer_alike(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(memory_brain, "path", lambda: Path(tmp) / "m.json"):
            hidden = memory_brain.write_entry("agent:deepseek-study", title="t", content="c", tags=["a"])["entry"]
            with self.assertRaises(ValueError) as missing:
                memory_brain.read_entry(99)
            with self.assertRaises(ValueError) as secret:
                re_library.guard_entry(hidden["id"])
            self.assertEqual(str(secret.exception), f"memory entry #{hidden['id']} not found")
            self.assertEqual(str(missing.exception).replace("99", str(hidden["id"])), str(secret.exception))
            with self.assertRaises(ValueError) as listed:
                re_library.hide_from_members(memory_brain.read_entry(hidden["id"]))
            self.assertEqual(str(listed.exception), str(secret.exception))

    def test_a_member_list_is_filtered_before_the_limit_and_leaks_no_count_or_names(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(memory_brain, "path", lambda: Path(tmp) / "m.json"):
            for i in range(3):
                memory_brain.write_entry("alice", title=f"shown {i}", content="c", tags=["open"], project="p-open")
            for i in range(3):
                memory_brain.write_entry("agent:deepseek-study", title=f"secret {i}", content="c", tags=["tag-secret"], project="p-secret", category="reference")
            memory_brain.write_entry("bob", title="re", content="c", tags=["re-library", "tag-re"], project="p-re")
            owner = memory_brain.list_entries(limit=100)
            self.assertEqual((owner["count"], len(owner["entries"])), (7, 7))
            self.assertIn("p-secret", owner["projects"])
            seen = memory_brain.list_entries(limit=3, hidden=re_library.is_hidden)
            self.assertEqual((seen["count"], len(seen["entries"])), (3, 3))
            self.assertEqual({e["title"] for e in seen["entries"]}, {"shown 0", "shown 1", "shown 2"})
            self.assertEqual((seen["projects"], seen["tags"]), (["p-open"], ["open"]))
            self.assertEqual(re_library.hide_from_members(seen), seen)
            found = memory_brain.search_entries("c", limit=2, hidden=re_library.is_hidden)
            self.assertEqual((found["count"], len(found["entries"])), (3, 2))


if __name__ == "__main__":
    unittest.main()
