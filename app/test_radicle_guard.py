"""Tests for the Radicle Data Guard (app/radicle_guard.py)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_pr_review as tp  # initializes the test env before pr_review is imported
del tp
import gate
import pr_review as pr
import radicle_guard as guard

REPO = "example-org/example-repo"
CONFIGURED_REPOS = ("example-org/example-repo",)


def make_diff(path, *added, new_file=True):
    """A unified diff adding `added` lines to `path` (new file by default)."""
    head = f"diff --git a/{path} b/{path}\nnew file mode 100644\n" if new_file else f"diff --git a/{path} b/{path}\n"
    head += f"--- {'/dev/null' if new_file else 'a/' + path}\n+++ b/{path}\n"
    head += f"@@ -0,0 +1,{len(added)} @@\n" if new_file else f"@@ -1,0 +1,{len(added)} @@\n"
    return head + "".join(f"+{line}\n" for line in added)


class RadicleGuardCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(guard, "TARGET_REPOS", CONFIGURED_REPOS)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_violation(self, report, path, line, category, explanation_part, replacement_part):
        matches = [v for v in report["violations"] if v["path"] == path and v["line"] == line and v["category"] == category]
        self.assertEqual(len(matches), 1, report["violations"])
        hit = matches[0]
        self.assertTrue(hit["explanation"].strip())
        self.assertIn(explanation_part, hit["explanation"])
        self.assertTrue(hit["replacement"].strip())
        self.assertIn(replacement_part, hit["replacement"])
        self.assertTrue(report["blocking_reasons"])
        self.assertTrue(report["summary"])
        return hit


class Categories(RadicleGuardCase):
    def test_direct_file_read(self):
        path = "opencw/Combat/PluginLoader.cs"
        diff = make_diff(path,
                         "using System.IO;",
                         "public class PluginLoader {",
                         '    var bytes = File.ReadAllBytes(Path.Combine(dir, "Fallout4.esm"));')
        report = guard.analyze_pr(REPO, diff)
        self.assertTrue(report["applies"])
        self.assert_violation(report, path, 3, "direct-file-read", "raw Fallout 4", "Radicle.Interop")

    def test_hardcoded_fo4_rules(self):
        path = "opencw/Core/SurvivalTuning.cs"
        diff = make_diff(path,
                         "using System;",
                         "public class SurvivalTuning {",
                         "    private const float HungerDrainRate = 0.35f;")
        report = guard.analyze_pr(REPO, diff)
        hit = self.assert_violation(report, path, 3, "hardcoded-fo4-rules", "hardcoded Fallout 4", "Radicle.Interop")
        self.assertIn("GMST", hit["replacement"])
        self.assertIn("HC_Manager", hit["replacement"])

    def test_string_matched_data(self):
        path = "opencw/Core/Consumables.cs"
        diff = make_diff(path,
                         "using System;",
                         "public class Consumables {",
                         '    public bool IsAntibiotic(string itemName) => itemName.Contains("Antibiotic");')
        report = guard.analyze_pr(REPO, diff)
        hit = self.assert_violation(report, path, 3, "string-matched-data", "Antibiotic", "KYWD")
        self.assertIn("Radicle.Interop", hit["replacement"])

    def test_unwired_parity(self):
        path = "opencw/Combat/StealthSystem.cs"
        diff = make_diff(path,
                         "using System;",
                         "namespace OpenCw.Combat;",
                         "public class StealthSystem { // Fallout 4 parity for detection")
        report = guard.analyze_pr(REPO, diff)
        hit = self.assert_violation(report, path, 3, "unwired-parity", "StealthSystem", "Radicle.Interop")
        self.assertIn("opencw/scripts/", hit["explanation"])
        self.assertIn("GMST", hit["replacement"])

    def test_unwired_parity_live_caller_in_work_checkout_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "opencw" / "scripts"
            scripts.mkdir(parents=True)
            (scripts / "Caller.cs").write_text("var system = new StealthSystem();", encoding="utf-8")
            path = "opencw/Combat/StealthSystem.cs"
            diff = make_diff(path,
                             "using System;",
                             "namespace OpenCw.Combat;",
                             "public class StealthSystem { // Fallout 4 parity for detection")
            report = guard.analyze_pr(REPO, diff, work=tmp)
            self.assertEqual([v for v in report["violations"] if v["category"] == "unwired-parity"], [])


class Allowed(RadicleGuardCase):
    def test_pure_math_geometry_and_save_json(self):
        path = "opencw/Core/SpatialHash.cs"
        diff = make_diff(path,
                         "using System;",
                         "public class SpatialHash {",
                         "    private const float CellSize = 16f;",
                         "    var json = File.ReadAllText(\"savegame.json\");")
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_thin_fallback_next_to_real_radicle_loader(self):
        path = "opencw/Core/DamageTuning.cs"
        diff = make_diff(path,
                         "using Radicle.Interop;",
                         "public class DamageTuning {",
                         "    private const float DamageMultiplier = 1.25f; // fallback default if the GMST is missing",
                         "    var gmst = Radicle.TryGetGameSetting(\"fDamageMultiplier\");")
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_tests_fixtures_are_skipped(self):
        diff = (make_diff("tests/Fixtures/PluginLoaderTests.cs",
                          '    var bytes = File.ReadAllBytes("Fallout4.esm");',
                          "    private const float HungerDrainRate = 0.35f;")
                + make_diff("opencw/Core/WidgetSpec.cs",
                            '    var bytes = File.ReadAllBytes("Fallout4.esm");'))
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_non_fo4_file_reads_are_allowed(self):
        path = "opencw/Core/AssetLoader.cs"
        diff = make_diff(path,
                         "using System.IO;",
                         "public class AssetLoader {",
                         '    var a = File.ReadAllText("settings.json");',
                         '    var b = File.ReadAllText("scene.tscn");',
                         '    var c = File.ReadAllText("effect.gdshader");')
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_launcher_generators_build_paths_and_rendering_math_do_not_false_positive(self):
        diff = (
            make_diff("launcher/GardenLauncher/Graph/GraphInspection.cs",
                      '    if (appName.Contains("VS Code") || fileName.EndsWith(".exe")) return;')
            + make_diff("opencw/OpenCw.Generators/CompatibilityRegistryGenerator.cs",
                        '    if (typeName == "global::System.NotImplementedException") return;')
            + make_diff("opencw/Build/FarShadowBuild/FarShadowStore.cs",
                        '    if (fileName.Contains("..") || fileName.StartsWith("tiles_")) return;')
            + make_diff("opencw/OpenCw.Core/Compression/GardenPackContainer.cs",
                        '    if (fileName.EndsWith(".tmp") || name.Contains(".")) return;')
            + make_diff("opencw/Services/Rendering/Eye/EyeAppearanceConfig.cs",
                        "    public float LimbusWidth = 0.34f;",
                        "    public float HexStagger = 0.5f;")
        )
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])


class Contract(RadicleGuardCase):
    def test_applies(self):
        with mock.patch.object(guard, "TARGET_REPOS", ()), mock.patch.dict(os.environ, {"RADICLE_GUARD_REPOS": ""}):
            self.assertFalse(guard.applies("example-org/example-repo"))
            self.assertFalse(guard.applies("someone/other-repo"))
            self.assertFalse(guard.applies(None))
            self.assertFalse(guard.applies(""))
        with mock.patch.object(guard, "TARGET_REPOS", ()), mock.patch.dict(os.environ, {"RADICLE_GUARD_REPOS": "o/a, X/Y"}):
            self.assertTrue(guard.applies("o/a"))
            self.assertTrue(guard.applies("x/y"))
            self.assertFalse(guard.applies("o/b"))
        with mock.patch.object(guard, "TARGET_REPOS", CONFIGURED_REPOS), mock.patch.dict(os.environ, {"RADICLE_GUARD_REPOS": ""}):
            self.assertTrue(guard.applies(REPO))

    def test_non_applicable_repo_report(self):
        report = guard.analyze_pr("someone/other", make_diff("opencw/a.cs", "x"))
        self.assertEqual(report, {"repo": "someone/other", "applies": False, "violations": [],
                                  "blocking_reasons": [], "summary": ""})

    def test_finding(self):
        hit = {"path": "opencw/Combat/PluginLoader.cs", "line": 3, "category": "direct-file-read",
               "explanation": "opens raw Fallout 4 files directly", "replacement": "Radicle.Interop GetRecord"}
        expected_title = f"Radicle Data Guard ({hit['category']}): {hit['explanation']}"[:120]
        self.assertEqual(guard.finding(hit), {
            "severity": "high", "kind": "correctness", "path": hit["path"], "line": hit["line"],
            "title": expected_title,
            "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}",
        })

    def test_uncovered(self):
        violation = {"path": "opencw/a.cs", "line": 10, "category": "direct-file-read",
                     "explanation": "raw read", "replacement": "Radicle.Interop"}
        guard_finding = {"path": "opencw/a.cs", "line": 12, "severity": "high", "kind": "correctness",
                         "title": "Radicle Data Guard (direct-file-read): raw read"}
        self.assertEqual(guard.uncovered([violation], [guard_finding], [], []), [])
        exact = dict(guard_finding, line=10, title="anything")
        self.assertEqual(guard.uncovered([violation], [], [], [dict(exact, status="open")]), [])
        far = dict(guard_finding, line=13)
        self.assertEqual(guard.uncovered([violation], [far], [], []), [violation])
        unrelated = dict(guard_finding, title="Null deref")
        self.assertEqual(guard.uncovered([violation], [unrelated], [], []), [violation])

    def test_section(self):
        violations = [{"path": "opencw/a.cs", "line": 10, "category": "string-matched-data",
                       "explanation": "matches names as strings", "replacement": "KYWD via Radicle.Interop"}]
        text = guard.section(violations, lambda value: value.replace("strings", "strings!"))
        self.assertTrue(text.startswith("### Radicle Data Guard (blocking)"))
        self.assertIn("`opencw/a.cs:10`", text)
        self.assertIn("string-matched-data", text)
        self.assertIn("matches names as strings!", text)
        self.assertIn("KYWD via Radicle.Interop", text)
        self.assertEqual(guard.section([], lambda value: value), "")

    def test_prompt_block(self):
        hit = {"path": "opencw/a.cs", "line": 10, "category": "direct-file-read",
               "explanation": "raw read", "replacement": "Radicle.Interop"}
        report = {"violations": [hit]}
        block = guard.prompt_block(REPO, report)
        self.assertIn("<radicle_data_guard>", block)
        self.assertIn("</radicle_data_guard>", block)
        for category in guard.CATEGORIES:
            self.assertIn(category, block)
        self.assertIn("opencw/a.cs:10", block)
        self.assertIn("file:line", block)
        self.assertEqual(guard.prompt_block("someone/other", report), "")

    def test_save_load_and_gate_statuses_for(self):
        report = guard.analyze_pr(REPO, make_diff("opencw/Combat/PluginLoader.cs",
                                                  "using System.IO;",
                                                  "public class PluginLoader {",
                                                  '    var bytes = File.ReadAllBytes(Path.Combine(dir, "Fallout4.esm"));'))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pr, "DATA", Path(tmp)):
            saved = guard.save(REPO, 7, "abc1234", report)
            self.assertEqual(saved["sha"], "abc1234")
            self.assertEqual(guard.load(REPO, 7, sha="abc1234")["violations"], report["violations"])
            self.assertIsNone(guard.load(REPO, 7, sha="other"))
            self.assertIsNone(guard.load(REPO, 99))
            row = {"repo": REPO, "number": 7, "sha": "abc1234", "draft": False, "checks": "success", "not_ready": []}
            statuses = dict((context, state) for context, state, _description in gate.statuses_for(row))
            self.assertEqual(statuses.get(guard.STATUS), "failure")

    def test_status_for(self):
        self.assertEqual(guard.status_for({}), ("success", "No Radicle data bypasses or fake FO4 rules detected"))
        self.assertEqual(guard.status_for({"violations": [], "blocking_reasons": []}),
                         ("success", "No Radicle data bypasses or fake FO4 rules detected"))
        hit = {"path": "opencw/a.cs", "line": 10, "category": "direct-file-read",
               "explanation": "raw read", "replacement": "Radicle.Interop"}
        state, description = guard.status_for({"violations": [hit], "blocking_reasons": [f"{hit['path']}:10 [direct-file-read] raw read"]})
        self.assertEqual(state, "failure")
        self.assertLessEqual(len(description), 140)
        self.assertIn("opencw/a.cs:10", description)
        open_finding = {"status": "open", "severity": "high", "title": "Radicle Data Guard (direct-file-read): raw read"}
        self.assertEqual(guard.status_for({"violations": [], "blocking_reasons": []}, open_findings=[open_finding])[0], "failure")

    def test_publish(self):
        guard.PUBLISHED.clear()
        fake_gate = mock.Mock()
        fake_gate.PUBLISHED = {}
        report = {"violations": [{"path": "opencw/a.cs", "line": 10, "category": "direct-file-read",
                                  "explanation": "raw read", "replacement": "Radicle.Interop"}],
                  "blocking_reasons": ["opencw/a.cs:10 [direct-file-read] raw read"]}
        with mock.patch.object(pr, "configured", return_value={"github": True}), \
                mock.patch.object(pr, "gh_write") as gh_write, \
                mock.patch.object(pr, "PUBLIC_URL", "", create=True), \
                mock.patch.object(pr, "gate", fake_gate, create=True):
            self.assertTrue(guard.publish(REPO, 7, "abc1234", report))
            gh_write.assert_called_once()
            method, endpoint, payload = gh_write.call_args[0]
            self.assertEqual((method, endpoint), ("POST", f"/repos/{REPO}/statuses/abc1234"))
            self.assertEqual(payload["context"], guard.STATUS)
            self.assertEqual(payload["state"], "failure")
            key = (REPO, "abc1234", guard.STATUS)
            self.assertEqual(guard.PUBLISHED[key], ("failure", payload["description"]))
            self.assertEqual(fake_gate.PUBLISHED[key], ("failure", payload["description"]))
            self.assertFalse(guard.publish(REPO, 7, "abc1234", report))
            self.assertEqual(gh_write.call_count, 1)
        guard.PUBLISHED.clear()

    def test_hud_effect_icon_frame_ids_are_not_false_positives(self):
        diff = (
            "diff --git a/opencw/OpenCw.Ui/Hud/HudExperienceAndCompass.cs b/opencw/OpenCw.Ui/Hud/HudExperienceAndCompass.cs\n"
            "--- a/opencw/OpenCw.Ui/Hud/HudExperienceAndCompass.cs\n"
            "+++ b/opencw/OpenCw.Ui/Hud/HudExperienceAndCompass.cs\n"
            "@@ -119,0 +119,9 @@\n"
            "+public static class HudEffectIcon\n"
            "+{\n"
            "+    public const int None = 1;\n"
            "+    public const int Disease = 50;\n"
            "+    public const int Hunger = 52;\n"
            "+    public const int Thirst = 53;\n"
            "+    public const int Chems = 54;\n"
            "+    public const int Max = 59;\n"
            "+}\n"
        )
        report = guard.analyze_pr(REPO, diff)
        self.assertEqual(report["violations"], [])

    def test_arrow_class_is_not_mistaken_for_ui_row(self):
        diff = (
            "diff --git a/opencw/OpenCw.Combat/Arrow.cs b/opencw/OpenCw.Combat/Arrow.cs\n"
            "--- a/opencw/OpenCw.Combat/Arrow.cs\n"
            "+++ b/opencw/OpenCw.Combat/Arrow.cs\n"
            "@@ -1,0 +1,4 @@\n"
            "+public class Arrow\n"
            "+{\n"
            "+    public const float DamageMultiplier = 2.0f;\n"
            "+}\n"
        )
        report = guard.analyze_pr(REPO, diff)
        self.assertEqual(len(report["violations"]), 1)
        self.assertEqual(report["violations"][0]["category"], "hardcoded-fo4-rules")


if __name__ == "__main__":
    unittest.main()
