"""Unit tests for app/goal_projection.py (Target Code Projection & Code Proof)."""
import unittest

import goal_projection as gp


class GoalProjectionTests(unittest.TestCase):
    def setUp(self):
        self.summary = {
            "files": [
                "src/OpenCw.Core/PlayHost.cs",
                "src/OpenCw.Core/Weather/WeatherSystem.cs",
                "src/OpenCw.Core/Ui/LegacyFallbackUi.cs",
                "src/OpenCw.Core/Audio/UnusedAudio.cs",
                "tests/OpenCw.Tests/WeatherTests.cs",
            ],
            "file_symbols": {
                "src/OpenCw.Core/PlayHost.cs": 12,
                "src/OpenCw.Core/Weather/WeatherSystem.cs": 9,
                "src/OpenCw.Core/Ui/LegacyFallbackUi.cs": 20,
                "src/OpenCw.Core/Audio/UnusedAudio.cs": 4,
                "tests/OpenCw.Tests/WeatherTests.cs": 5,
            },
            "file_edges": [
                ("src/OpenCw.Core/PlayHost.cs", "src/OpenCw.Core/Weather/WeatherSystem.cs", "calls", 3),
                ("tests/OpenCw.Tests/WeatherTests.cs", "src/OpenCw.Core/Weather/WeatherSystem.cs", "calls", 2),
            ],
        }

    def test_clean_blueprint_validates_and_normalizes(self):
        bp = gp.clean_blueprint({
            "must_exist": "src\\OpenCw.Core\\Weather\\WeatherSystem.cs, WeatherSystem.cs",
            "must_connect": "PlayHost.cs -> WeatherSystem.cs\nUiBootstrap.cs → PipBoyMenu.cs",
            "must_remove": ["opencw/probes/"],
            "require_tests": True,
        })
        self.assertEqual(bp["must_exist"], ["src/OpenCw.Core/Weather/WeatherSystem.cs", "WeatherSystem.cs"])
        self.assertEqual(len(bp["must_connect"]), 2)
        self.assertEqual(bp["must_remove"], ["opencw/probes"])
        self.assertTrue(bp["require_tests"])
        self.assertIsNone(gp.clean_blueprint({"must_exist": [], "must_connect": [], "must_remove": [], "require_tests": False}))

    def test_evaluate_projection_detects_verified_missing_isolated_and_still_present(self):
        goal = {
            "id": "g1",
            "title": "Weather + UI Cleanup",
            "segments": [{"id": "s1", "title": "Main", "milestones": [{"id": "m1", "title": "Done", "done": True}]}],
            "blueprint": {
                "must_exist": ["WeatherSystem.cs", "UnusedAudio.cs", "MissingSky.cs"],
                "must_connect": [
                    {"from": "PlayHost.cs", "to": "WeatherSystem.cs"},
                    {"from": "PlayHost.cs", "to": "MissingSky.cs"},
                ],
                "must_remove": ["LegacyFallbackUi.cs", "opencw/probes/"],
                "require_tests": True,
            },
        }
        res = gp.evaluate_projection(goal, self.summary, audit={}, pr_files=["src/OpenCw.Core/Weather/WeatherSystem.cs"])
        self.assertEqual(res["confidence"], "high")
        self.assertEqual(res["total_contracts"], 8)
        # Verified: WeatherSystem.cs (exist), PlayHost->WeatherSystem (connect), opencw/probes (removed), require_tests (WeatherTests)
        self.assertEqual(res["passed_contracts"], 4)
        self.assertEqual(res["code_proof_pct"], 50)
        self.assertIn("Milestones are 100% checked", res["mismatch_warning"])

        by_target = {(c["kind"], c["target"]): c["status"] for c in res["contracts"]}
        self.assertEqual(by_target[("must_exist", "WeatherSystem.cs")], "verified")
        self.assertEqual(by_target[("must_exist", "UnusedAudio.cs")], "isolated")
        self.assertEqual(by_target[("must_exist", "MissingSky.cs")], "missing")
        self.assertEqual(by_target[("must_connect", "PlayHost.cs -> WeatherSystem.cs")], "verified")
        self.assertEqual(by_target[("must_connect", "PlayHost.cs -> MissingSky.cs")], "missing")
        self.assertEqual(by_target[("must_remove", "LegacyFallbackUi.cs")], "still_present")
        self.assertEqual(by_target[("must_remove", "opencw/probes")], "verified")
        self.assertEqual(by_target[("require_tests", "Test coverage")], "verified")

        node_states = {n["state"] for n in res["projection_graph"]["nodes"]}
        self.assertTrue({"verified", "isolated", "missing", "still_present"}.issubset(node_states))

    def test_draft_blueprint_splits_removals_connections_and_targets(self):
        goal = {
            "id": "g2",
            "title": "Codebase Diet & Weather Wiring",
            "description": "Wire PlayHost.cs -> WeatherSystem.cs and remove opencw/probes/",
            "segments": [
                {"id": "s1", "title": "Cleanup", "milestones": [
                    {"id": "m1", "title": "Delete LegacyFallbackUi.cs", "done": False},
                    {"id": "m2", "title": "Implement CloudRenderer.cs", "done": False},
                ]}
            ],
        }
        draft = gp.draft_blueprint(goal, pr_files=["src/OpenCw.Core/Weather/WeatherSystem.cs"])
        self.assertIn("opencw/probes", draft["must_remove"])
        self.assertIn("LegacyFallbackUi.cs", draft["must_remove"])
        self.assertIn("CloudRenderer.cs", draft["must_exist"])
        self.assertTrue(any(c["from"] == "PlayHost.cs" and c["to"] == "WeatherSystem.cs" for c in draft["must_connect"]))


if __name__ == "__main__":
    unittest.main()
