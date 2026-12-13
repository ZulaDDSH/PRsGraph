import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures  # sets REPOS before pr_review is imported
del fixtures
import chat
import learning
import mcp_core as core
import memory_brain
import opencode_direct
import pr_review as pr
import study_loop


class StudyLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = pr.DATA
        self.orig_oc = pr.OPENCODE_MODELS
        self.orig_repos = pr.REPOS
        pr.DATA = Path(self.tmp.name)
        pr.REPOS = ["org/repo"]
        pr.OPENCODE_MODELS = {"oc_deepseek_v4_1_flash": "deepseek-v4.1-flash"}
        core.HOST = pr
        patch = mock.patch.object(core, "EMBEDDED", True)
        patch.start()
        self.addCleanup(patch.stop)
        chat.HISTORY_CACHE.clear()

    def tearDown(self):
        pr.DATA = self.orig_data
        pr.OPENCODE_MODELS = self.orig_oc
        pr.REPOS = self.orig_repos
        self.tmp.cleanup()

    def test_owner_route_policy(self):
        self.assertIn("/review/api/study", pr.OWNER_ROUTES)
        self.assertIn("/review/api/study", pr.OWNER_READS)

    def test_curate_for_pr_selects_real_ids_only_and_uses_critique(self):
        # Seed 2 real active lessons
        learning.save({
            "next": 3,
            "items": [
                {"id": "L1", "status": "active", "source": "manual", "repo": "org/repo", "paths": ["src/**"], "text": "Always check bounds in C++ parsers.", "votes": 3},
                {"id": "L2", "status": "active", "source": "manual", "repo": "org/repo", "paths": [], "text": "Never use raw pointers in UI.", "votes": 1},
            ],
        })
        st = study_loop.load_state()
        st["latest_critique"]["updated_study_guidance"] = "Focus on memory safety lessons."
        study_loop.save_state(st)

        captured_prompts = []
        def fake_oc(prompt, system, model, timeout, max_tokens=1100):
            captured_prompts.append(prompt)
            return json.dumps({"selected_ids": ["L1", "L999"], "scoped_opinion": "- Check parser loop bounds in src/a.cpp."})

        with mock.patch.object(pr, "configured", return_value={"opencode": True, "claude": True}), \
             mock.patch.object(opencode_direct, "complete", side_effect=fake_oc):
            res = study_loop.curate_for_pr(pr, "org/repo", 12, "Fix parser", ["src/a.cpp"], "diff --git a/src/a.cpp")

        self.assertIsNotNone(res)
        self.assertEqual(res["selected_ids"], ["L1"])  # L999 rejected!
        self.assertEqual(len(res["trusted_lessons"]), 1)
        self.assertIn("Always check bounds", res["trusted_lessons"][0]["text"])
        self.assertIn("Check parser loop bounds", res["scoped_opinion"])
        self.assertIn("Focus on memory safety lessons", captured_prompts[0])

    def test_a_failed_curation_records_when_it_failed(self):
        learning.save({"next": 2, "items": [{"id": "L1", "status": "active", "source": "manual", "repo": "org/repo", "paths": [], "text": "Check bounds.", "votes": 3}]})
        with mock.patch.object(pr, "configured", return_value={"opencode": True, "claude": True}),              mock.patch.object(opencode_direct, "complete", side_effect=RuntimeError("boom")), mock.patch.object(study_loop.time, "time", return_value=1234567):
            self.assertIsNone(study_loop.curate_for_pr(pr, "org/repo", 12, "Fix", ["src/a.cpp"], "diff"))
        stats = study_loop.load_state()["stats"]
        self.assertEqual((stats["last_error"], stats["last_error_at"]), ("curate: boom", 1234567))

    def test_hourly_study_and_daily_critique_self_improvement_loop(self):
        # Seed a human Second Brain entry that Claude must NEVER be able to prune
        human = memory_brain.write_entry("example-user", title="Human Architecture Doc", content="Important human note", category="architecture", director=True)
        human_id = human["entry"]["id"]

        fake_study = json.dumps({
            "summary": "Studied recent parser fixes.",
            "brain_entries": [
                {"title": "Parser Bounds Pattern", "category": "architecture", "project": "example-tools", "tags": ["parser"], "content": "Always validate length before slicing."},
            ],
            "lesson_ideas": [{"repo": "org/repo", "paths": ["src/**"], "text": "Validate slice lengths."}],
        })
        with mock.patch.object(pr, "configured", return_value={"opencode": True, "claude": True}), \
             mock.patch.object(opencode_direct, "complete", return_value=fake_study):
            sres = study_loop.run_hourly_study(pr, force=True)

        self.assertTrue(sres["ok"])
        self.assertEqual(len(sres["created_brain_ids"]), 1)
        study_id = sres["created_brain_ids"][0]

        # Daily Claude Teacher critiques it and tries to prune BOTH study_id (allowed) and human_id (blocked!)
        fake_out = mock.Mock(returncode=0, stdout="ok", stderr="")
        crit_json = json.dumps({
            "what_went_well": "Good focus on parser bounds.",
            "what_to_fix": "Avoid generic titles.",
            "updated_study_guidance": "Include exact file paths in every Second Brain entry.",
            "prune_memory_ids": [study_id, human_id],
        })
        with mock.patch.object(pr, "configured", return_value={"opencode": True, "claude": True}), \
             mock.patch.object(pr, "claude_env", return_value={}), \
             mock.patch.object(pr, "cli_execute", return_value=fake_out), \
             mock.patch.object(pr, "parse_cli_output", return_value=(crit_json, {})):
            cres = study_loop.run_daily_critique(pr, force=True)

        self.assertTrue(cres["ok"])
        self.assertEqual(cres["pruned_ids"], [study_id])  # human_id NOT pruned!
        self.assertIn("Include exact file paths", study_loop.load_state()["latest_critique"]["updated_study_guidance"])
        # Verify human entry still exists in Second Brain
        remaining_ids = [e["id"] for e in memory_brain.list_entries(limit=50)["entries"]]
        self.assertIn(human_id, remaining_ids)
        self.assertNotIn(study_id, remaining_ids)


    def test_failed_study_waits_for_backoff_then_retries(self):
        ok = json.dumps({"summary": "fine", "brain_entries": [], "lesson_ideas": []})
        with mock.patch.object(pr, "configured", return_value={"opencode": True, "claude": True}),              mock.patch.object(opencode_direct, "complete", side_effect=[RuntimeError("model down"), RuntimeError("still down"), ok]) as oc:
            with self.assertRaises(RuntimeError):
                study_loop.run_hourly_study(pr, force=False)
            self.assertEqual(study_loop.run_hourly_study(pr, force=False), {"skipped": "backoff"})
            self.assertEqual(oc.call_count, 1)
            view = study_loop.status_view(pr)
            self.assertIn("model down", view["last_study_error"])
            self.assertGreater(view["last_study_attempt_at"], 0)
            self.assertEqual(view["last_study_at"], 0)

            st = study_loop.load_state()
            st["last_study_attempt_at"] -= study_loop.FAIL_RETRY_SEC + 1
            study_loop.save_state(st)
            with self.assertRaises(RuntimeError):
                study_loop.run_hourly_study(pr, force=False)
            self.assertEqual(oc.call_count, 2)

            st = study_loop.load_state()
            st["last_study_attempt_at"] -= study_loop.FAIL_RETRY_SEC + 1
            study_loop.save_state(st)
            self.assertTrue(study_loop.run_hourly_study(pr, force=False)["ok"])
            view = study_loop.status_view(pr)
            self.assertEqual(view["last_study_error"], "")
            self.assertGreater(view["last_study_at"], 0)
            self.assertEqual(study_loop.run_hourly_study(pr, force=False), {"skipped": "not_due"})

    def test_failed_critique_waits_for_backoff_and_force_ignores_it(self):
        bad = mock.Mock(returncode=1, stdout="", stderr="cli broke")
        with mock.patch.object(pr, "configured", return_value={"opencode": True, "claude": True}),              mock.patch.object(pr, "claude_env", return_value={}),              mock.patch.object(pr, "cli_execute", return_value=bad) as cli:
            with self.assertRaises(RuntimeError):
                study_loop.run_daily_critique(pr, force=False)
            self.assertEqual(study_loop.run_daily_critique(pr, force=False), {"skipped": "backoff"})
            self.assertEqual(cli.call_count, 1)
            self.assertTrue(study_loop.status_view(pr)["last_critique_error"])
            with self.assertRaises(RuntimeError):
                study_loop.run_daily_critique(pr, force=True)
            self.assertEqual(cli.call_count, 2)


if __name__ == "__main__":
    unittest.main()
