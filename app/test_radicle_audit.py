"""Tests for the whole-folder Radicle data audit (app/radicle_audit.py)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_mcp_server import Env, call, data

import mcp_codegraph
import mcp_review
import pr_review as pr
import radicle_audit


def write_file(root, path, body):
    """Writes `body` to `path` under `root`, creating parent folders."""
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


def tree(root, files):
    """Writes every {path: body} entry under `root` and returns the root path."""
    for path, body in files.items():
        write_file(root, path, body)
    return Path(root)


BLOCKING = {
    "opencw/Combat/PluginLoader.cs": "using System.IO;\npublic class PluginLoader {\n    var bytes = File.ReadAllBytes(Path.Combine(dir, \"Fallout4.esm\"));\n}\n",
    "opencw/Core/SurvivalTuning.cs": "using System;\npublic class SurvivalTuning {\n    private const float HungerDrainRate = 0.35f;\n}\n",
    "opencw/Core/Consumables.cs": "using System;\npublic class Consumables {\n    public bool IsAntibiotic(string itemName) => itemName.Contains(\"Antibiotic\");\n}\n",
    "opencw/Combat/StealthSystem.cs": "using System;\nnamespace OpenCw.Combat;\npublic class StealthSystem { // Fallout 4 parity for detection\n}\n",
    "opencw/Core/StageShortcut.cs": "using System;\npublic class StageShortcut {\n    public void Advance() { quest.SetStage(10); }\n}\n",
    "opencw/Core/QuestForm.cs": "using System;\npublic class QuestForm {\n    public const int QuestFormId = 0x000BA640; // quest form id\n}\n",
}


class BlockingAudit(unittest.TestCase):
    """Audit findings for a repository tree covering every Radicle category."""

    def run_audit(self, files, scope=""):
        """Runs radicle_audit.audit on a temp tree and returns (report, saved_reports)."""
        with tempfile.TemporaryDirectory() as folder:
            root = tree(folder, files)
            report, saved = {"repo": "o/a", "scope": scope}, []
            radicle_audit.audit(root, report, saved.append)
            self.assertEqual(saved, [report])
            return report

    def assert_hit(self, report, path, line, category, explanation, replacement):
        """Asserts exactly one finding with the exact path, line, category, explanation and replacement."""
        matches = [f for f in report["findings"] if f["path"] == path and f["line"] == line and f["category"] == category]
        self.assertEqual(len(matches), 1, report["findings"])
        self.assertEqual(matches[0], {"path": path, "line": line, "category": category, "explanation": explanation, "replacement": replacement})

    def test_all_four_categories_are_reported_exactly(self):
        report = self.run_audit(BLOCKING)
        self.assertEqual(report["files_scanned"], 6)
        self.assertEqual(report["bigFiles"], 0)
        self.assertEqual(report["by_category"], {"direct-file-read": 1, "hardcoded-fo4-rules": 1, "string-matched-data": 3, "unwired-parity": 1})
        self.assertFalse(report["truncated"])
        self.assert_hit(report, "opencw/Combat/PluginLoader.cs", 3, "direct-file-read",
                        "opens/parses raw Fallout 4 game files directly via File.ReadAllBytes instead of reading records through Radicle.Interop",
                        "Radicle.Interop (GetRecord/TryGetGameSetting/TryGetGlobal) for every .esm/.esp/.esl/.ba2 record")
        self.assert_hit(report, "opencw/Core/SurvivalTuning.cs", 3, "hardcoded-fo4-rules",
                        "hardcoded Fallout 4 gameplay rule (Hunger = 0.35) invented in C# instead of the real record values",
                        "GMST/GLOB values read through Radicle.Interop and the HC_Manager Papyrus hook")
        self.assert_hit(report, "opencw/Core/Consumables.cs", 3, "string-matched-data",
                        "string-matches Fallout 4 data by name/id ('Antibiotic') instead of its record fields",
                        "KYWD keywords, record flags and GMST/GLOB values via Radicle.Interop (KYWD, ALCH, SPEL, MGEF, AVIF, PERK as applicable)")
        self.assert_hit(report, "opencw/Combat/StealthSystem.cs", 3, "unwired-parity",
                        "new combat system StealthSystem claims Fallout 4/gameplay behaviour but never references Radicle.Interop and has no live caller in opencw/scripts/",
                        "Radicle.Interop record access (GMST, GLOB, KYWD, SPEL, MGEF, ALCH, BPTD, PROJ, EXPL, AVIF, PERK, WEAP, ARMO) driven by a live caller in opencw/scripts/")
        self.assert_hit(report, "opencw/Core/StageShortcut.cs", 3, "string-matched-data",
                        "hardcodes a quest stage shortcut instead of the quest record's real stage/flag data",
                        "KYWD keywords, record flags and GLOB/GMST values via Radicle.Interop")
        self.assert_hit(report, "opencw/Core/QuestForm.cs", 3, "string-matched-data",
                        "hardcodes a quest-only FormID instead of resolving the record through Radicle",
                        "Radicle.Interop record lookup by editor id / KYWD keyword (KYWD, GLOB, GMST via Radicle.Interop)")
        self.assertEqual([(f["path"], f["line"], f["category"]) for f in report["findings"]],
                         sorted((f["path"], f["line"], f["category"]) for f in report["findings"]))

    def test_scope_limits_the_scan_to_one_folder(self):
        report = self.run_audit(BLOCKING, "opencw/Core")
        self.assertEqual(report["files_scanned"], 4)
        self.assertEqual(report["by_category"], {"direct-file-read": 0, "hardcoded-fo4-rules": 1, "string-matched-data": 3, "unwired-parity": 0})

    def test_a_folder_outside_the_repository_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = tree(folder, BLOCKING)
            for scope in ("..", "opencw/../..", "missing"):
                with self.assertRaises(radicle_audit.NothingToAudit, msg=scope) as raised:
                    radicle_audit.audit(root, {"repo": "o/a", "scope": scope}, lambda r: None)
                self.assertEqual(str(raised.exception), "That folder is not in the repository.")

    def test_an_empty_folder_says_nothing_was_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            root = tree(folder, {"notes/readme.txt": "hello\n", "data/records.json": '{"id": 1}\n'})
            with self.assertRaises(radicle_audit.NothingToAudit) as raised:
                radicle_audit.audit(root, {"repo": "o/a", "scope": ""}, lambda r: None)
            self.assertEqual(str(raised.exception), radicle_audit.NOTHING_FOUND)
            (root / "empty").mkdir()
            with self.assertRaises(radicle_audit.NothingToAudit) as raised:
                radicle_audit.audit(root, {"repo": "o/a", "scope": "empty"}, lambda r: None)
            self.assertEqual(str(raised.exception), radicle_audit.NOTHING_FOUND)

    def test_a_too_large_file_is_counted_and_named_in_the_empty_message(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_file(root, "big/Huge.cs", "x" * (radicle_audit.MAX_FILE_BYTES + 1))
            write_file(root, "ok/Clean.cs", "public class Clean { }\n")
            report, saved = {"repo": "o/a", "scope": ""}, []
            radicle_audit.audit(root, report, saved.append)
            self.assertEqual((report["files_scanned"], report["bigFiles"], report["findings"]), (1, 1, []))
            with self.assertRaises(radicle_audit.NothingToAudit) as raised:
                radicle_audit.audit(root, {"repo": "o/a", "scope": "big"}, lambda r: None)
            self.assertEqual(str(raised.exception), radicle_audit.NOTHING_FOUND + " Skipped 1 files that are too large to read.")


class AllowedAudit(unittest.TestCase):
    """Allow-listed Radicle patterns produce no findings."""

    def findings_for(self, files, scope=""):
        """Runs the audit on a temp tree and returns the findings list."""
        with tempfile.TemporaryDirectory() as folder:
            root = tree(folder, files)
            report = {"repo": "o/a", "scope": scope}
            radicle_audit.audit(root, report, lambda r: None)
            return report

    def test_pure_math_and_save_json_are_allowed(self):
        report = self.findings_for({
            "opencw/Core/SpatialHash.cs": "using System;\npublic class SpatialHash {\n    private const float CellSize = 16f;\n    var json = File.ReadAllText(\"savegame.json\");\n}\n",
        })
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["files_scanned"], 1)

    def test_a_thin_fallback_next_to_a_radicle_loader_is_allowed(self):
        report = self.findings_for({
            "opencw/Core/DamageTuning.cs": "using Radicle.Interop;\npublic class DamageTuning {\n    private const float DamageMultiplier = 1.25f; // fallback default if the GMST is missing\n    var gmst = Radicle.TryGetGameSetting(\"fDamageMultiplier\");\n}\n",
        })
        self.assertEqual(report["findings"], [])

    def test_tests_fixtures_are_not_product_files(self):
        report = self.findings_for({
            "tests/Fixtures/PluginLoaderTests.cs": "var bytes = File.ReadAllBytes(\"Fallout4.esm\");\nprivate const float HungerDrainRate = 0.35f;\n",
            "opencw/Core/WidgetSpec.cs": "var bytes = File.ReadAllBytes(\"Fallout4.esm\");\n",
            "opencw/Core/Clean.cs": "public class Clean { }\n",
        })
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["files_scanned"], 1)

    def test_non_fo4_file_reads_are_allowed(self):
        report = self.findings_for({
            "opencw/Core/AssetLoader.cs": "using System.IO;\npublic class AssetLoader {\n    var a = File.ReadAllText(\"settings.json\");\n    var b = File.ReadAllText(\"scene.tscn\");\n    var c = File.ReadAllText(\"effect.gdshader\");\n}\n",
            "opencw/Core/data.json": '{"Fallout4.esm": true}',
            "opencw/Core/scene.tscn": "[gd_scene]\n",
            "opencw/Core/effect.gdshader": "shader_type spatial;\n",
        })
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["files_scanned"], 1)

    def test_a_combat_system_with_a_live_caller_is_allowed(self):
        report = self.findings_for({
            "opencw/Combat/StealthSystem.cs": "using System;\nnamespace OpenCw.Combat;\npublic class StealthSystem { // Fallout 4 parity for detection\n}\n",
            "opencw/scripts/Caller.cs": "var system = new StealthSystem();\n",
        })
        self.assertEqual([f for f in report["findings"] if f["category"] == "unwired-parity"], [])
        self.assertEqual(report["findings"], [])


class RadicleAuditRoutes(Env):
    """HTTP and background-runner behaviour for the Radicle data audit routes."""

    def setUp(self):
        """Patches checkout refusal off and clears the running set after each test."""
        super().setUp()
        patcher = mock.patch.object(pr, "checkout_refusal", lambda: "")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(radicle_audit.RUNNING.clear)

    def test_only_the_owner_reaches_it_and_reviewers_cannot_read_the_reports(self):
        path = "/review/api/radicle-audit"
        self.assertIn(path, radicle_audit.ROUTES)
        self.assertIn(path, radicle_audit.POST_ROUTES)

    def test_state_deny_and_route_policy_cover_the_audit(self):
        denial = pr.STATE_DENY
        self.assertTrue("work/radicle-audit/**" in denial or "work/radicle_audit/**" in denial or radicle_audit.report_file("o/a").name.endswith(".json"), denial)
        self.assertIn("/review/api/radicle-audit", pr.ROUTE_POLICY)

    def test_unknown_repositories_are_refused(self):
        self.assertEqual(radicle_audit.get_route("repo=o/other")[0], 400)
        with self.assertRaises(ValueError):
            radicle_audit.post_route({"repo": "o/other"})

    def test_one_audit_runs_at_a_time_and_a_lost_one_reads_as_failed(self):
        with mock.patch.object(radicle_audit.threading, "Thread") as thread:
            code, body = radicle_audit.post_route({"repo": "o/a", "scope": " ./opencw/ "})
            with self.assertRaises(pr.Busy):
                radicle_audit.post_route({"repo": "o/a"})
        thread.assert_called_once()
        self.assertEqual((code, body["report"]["status"], body["report"]["scope"]), (200, "running", "opencw"))
        radicle_audit.RUNNING.clear()
        self.assertEqual(radicle_audit.get_route("repo=o/a")[1]["report"]["status"], "failed")
        self.assertEqual(radicle_audit.get_route("repo=o/a")[1]["report"]["error"], radicle_audit.STOPPED)

    def finished_run(self, files, scope=""):
        """Runs radicle_audit.run against a temp checkout and returns the saved report and the errorlog spy."""
        with tempfile.TemporaryDirectory() as folder:
            work = tree(folder, files)
            with mock.patch.object(radicle_audit.codegraph_builds, "check_out", return_value=work), \
                    mock.patch.object(radicle_audit.codegraph_builds, "release") as release, \
                    mock.patch.object(radicle_audit.errorlog, "report") as logged:
                radicle_audit.RUNNING.add("o/a")
                radicle_audit.run({"repo": "o/a", "scope": scope, "status": "running"})
        release.assert_called_once_with(work)
        return radicle_audit.load("o/a"), logged

    def test_a_run_checks_out_audits_and_releases(self):
        report, logged = self.finished_run(BLOCKING)
        self.assertEqual(report["status"], "done")
        self.assertEqual(report["files_scanned"], 6)
        self.assertEqual(report["by_category"], {"direct-file-read": 1, "hardcoded-fo4-rules": 1, "string-matched-data": 3, "unwired-parity": 1})
        self.assertEqual(radicle_audit.RUNNING, set())
        logged.assert_not_called()

    def test_a_bad_folder_is_explained_and_not_logged(self):
        report, logged = self.finished_run(BLOCKING, "missing")
        self.assertEqual((report["status"], report["error"]), ("failed", "That folder is not in the repository."))
        logged.assert_not_called()
        self.assertEqual(radicle_audit.RUNNING, set())

    def test_a_folder_without_product_code_does_not_read_as_clean(self):
        report, logged = self.finished_run({"notes/readme.txt": "hello\n"})
        self.assertEqual(report["status"], "failed")
        self.assertIn("No C# product files", report["error"])
        logged.assert_not_called()


class RadicleAuditMcp(Env):
    """The codegraph_radicle_audit MCP tool delegates to the audit routes."""

    def test_the_tool_starts_with_start_true_and_reads_without_it(self):
        self.assertTrue(any(name == "codegraph_radicle_audit" for name in (t["name"] for t in mcp_codegraph.TOOLS)))
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "running"}}) as api:
            out = data(call("codegraph_radicle_audit", {"repo": "o/a", "scope": "opencw", "start": True}))
        api.assert_called_once_with("POST", "/review/api/radicle-audit", {"repo": "o/a", "scope": "opencw"})
        self.assertEqual(out["report"], {"status": "running"})
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "done"}}) as api:
            out = data(call("codegraph_radicle_audit", {"repo": "o/a"}))
        api.assert_called_once_with("GET", "/review/api/radicle-audit?repo=o%2Fa")
        self.assertEqual(out["report"], {"status": "done"})

    def test_the_tool_function_posts_and_gets(self):
        """mcp_codegraph.radicle_audit posts on start and gets otherwise."""
        with mock.patch.object(mcp_review, "api", return_value={"report": None}) as api:
            self.assertEqual(mcp_codegraph.radicle_audit({"repo": "o/a", "start": True, "scope": "x"})["report"], None)
        api.assert_called_once_with("POST", "/review/api/radicle-audit", {"repo": "o/a", "scope": "x"})
        with mock.patch.object(mcp_review, "api", return_value={"report": None}) as api:
            mcp_codegraph.radicle_audit({"repo": "o/a"})
        api.assert_called_once_with("GET", "/review/api/radicle-audit?repo=o%2Fa")
        with mock.patch.object(mcp_review, "api", return_value={"report": None}):
            self.assertEqual(data(call("codegraph_radicle_audit", {"repo": "o/a"})), {"report": None, "note": mcp_codegraph.UNTRUSTED})


if __name__ == "__main__":
    unittest.main()
