import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures  # sets REPOS before pr_review is imported
del fixtures
import director_deputy
import disproval
import explaincheck
import findings
import local_model
import mcp_core
import mcp_models
import opencode_direct
import pr_bundle
import pr_review as pr
import reviewer
import study_loop
import zen
from test_opencode_direct import Wire, http_error, sse


class PrBundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = pr.DATA
        self.orig_oc = pr.OPENCODE_MODELS
        self.orig_repos = pr.REPOS
        pr.DATA = Path(self.tmp.name)
        pr.REPOS = ["org/repo"]
        pr.OPENCODE_MODELS = {
            "oc_deepseek_v4_1_flash": "deepseek-v4.1-flash",
            "oc_hy4_flash_free": "hy4-flash-free",
            "oc_beam_free": "beam-free",
        }

    def tearDown(self):
        deadline = time.monotonic() + 3
        while pr_bundle._ACTIVE and time.monotonic() < deadline:
            time.sleep(0.01)
        pr.DATA = self.orig_data
        pr.OPENCODE_MODELS = self.orig_oc
        pr.REPOS = self.orig_repos
        self.tmp.cleanup()

    def test_pick_model_prefers_free_opencode_models(self):
        self.assertEqual(pr_bundle.pick_model(pr), "oc_hy4_flash_free")
        self.assertEqual(pr_bundle.pick_model(pr, "oc_deepseek_v4_1_flash"), "oc_deepseek_v4_1_flash")

    def test_process_bundle_validates_findings_and_dispatches_actions(self):
        store = {
            "repo": "org/repo",
            "number": 42,
            "model": "sonnet",
            "findings": [
                {"id": "F1", "status": "open", "severity": "medium", "path": "src/a.cpp", "line": 10, "title": "Bounds check"},
                {"id": "F2", "status": "open", "severity": "low", "path": "src/b.cpp", "line": 20, "title": "Raw flag"},
            ],
        }
        findings.save("org/repo", 42, "sonnet", store)

        # Model proposes 2 real findings + 1 hallucinated F99
        fake_llm = json.dumps({
            "actions": [
                {"model": "sonnet", "finding_id": "F1", "action": "resolve", "reason": "Added bounds check in commit abc123"},
                {"model": "sonnet", "finding_id": "F2", "action": "teach", "reason": "Intentional raw flag", "scope": "repo", "glob": "src/**"},
                {"model": "sonnet", "finding_id": "F99", "action": "resolve", "reason": "Hallucinated"},
            ]
        })
        dispatched = []

        def fake_route(body):
            dispatched.append(body)
            return 200, {"ok": True}

        with mock.patch.object(pr, "configured", return_value={"opencode": True, "github": True}), \
             mock.patch.object(opencode_direct, "complete", return_value=fake_llm), \
             mock.patch.object(disproval, "route", side_effect=fake_route):
            res = pr_bundle.process_bundle(pr, "org/repo", 42, "Fixed F1; F2 is intentional", user="example-user", agent="worker-1")

        self.assertTrue(res["ok"])
        self.assertEqual(res["parser_model"], "oc_hy4_flash_free")
        self.assertEqual(len(res["applied"]), 2)
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(res["skipped"][0]["finding_id"], "F99")
        self.assertEqual(len(dispatched), 2)
        self.assertEqual(dispatched[0]["action"], "resolve")
        self.assertEqual(dispatched[1]["action"], "teach")
        self.assertEqual(dispatched[1]["scope"], "repo")
        self.assertEqual(dispatched[1]["glob"], "src/**")
        self.assertEqual(dispatched[1]["agent"], "worker-1")

    def test_retired_models_are_skipped_after_the_provider_says_so(self):
        pr.OPENCODE_MODELS = {"oc_hy4_flash_free": "hy4-flash-free", "oc_beam_free": "beam-free",
                              "oc_iceman_contributor_free": "iceman-contributor-free", "oc_deepseek_v4_1_flash": "deepseek-v4.1-flash"}
        findings.save("org/repo", 42, "sonnet", {"repo": "org/repo", "number": 42, "model": "sonnet",
                                                 "findings": [{"id": "F1", "status": "open", "severity": "low", "title": "Bounds check"}]})
        asked = []

        def provider(req, timeout):
            model_id = json.loads(req.data)["model"]
            asked.append(model_id)
            if model_id == "deepseek-v4.1-flash":
                return Wire(sse('{"actions": []}'))(req, timeout)
            code = 410 if model_id == "beam-free" else 400
            raise http_error(code, json.dumps({"error": {"message": f"Model {model_id} isn't included in OpenCode Go."}}).encode())

        with mock.patch.dict(opencode_direct.GONE, clear=True), mock.patch.object(opencode_direct, "open_stream", provider), \
             mock.patch.object(pr, "opencode_key", lambda: "k" * 20), mock.patch.object(pr, "configured", return_value={"opencode": True, "claude": True}), \
             mock.patch.object(mcp_core, "host", return_value=pr), mock.patch.object(zen, "PR", pr), \
             mock.patch.object(pr, "MODELS", tuple(pr.OPENCODE_MODELS)), \
             mock.patch.dict(os.environ, {"OPENCODE_TRIAGE_FALLBACK": "", "OPENCODE_API_KEY": "k" * 20}), mock.patch.dict(zen.GO_DOWN, {"until": 0.0}):
            first = pr_bundle.process_bundle(pr, "org/repo", 42, "Fixed F1", user="u")
            second = pr_bundle.process_bundle(pr, "org/repo", 42, "Fixed F1", user="u", requested_model="oc_beam_free")
            self.assertEqual(asked, ["hy4-flash-free", "beam-free", "deepseek-v4.1-flash", "deepseek-v4.1-flash"])
            self.assertEqual((first["parser_model"], second["parser_model"]), ("oc_deepseek_v4_1_flash",) * 2)

            listed = {m["name"]: m for m in mcp_models.list_models({})["models"]}
            self.assertFalse(listed["oc_beam_free"]["ask_model"])
            self.assertIn("isn't included", listed["oc_beam_free"]["reason"])
            self.assertTrue(listed["oc_deepseek_v4_1_flash"]["ask_model"])
            self.assertEqual(pr.model_names()["oc_beam_free"], "beam-free (no longer offered) (OpenCode)")
            self.assertEqual(pr.providers()["opencode"]["models"]["oc_hy4_flash_free"], "hy4-flash-free (no longer offered)")
            self.assertEqual(director_deputy.resolve_model(pr, {"model": "oc_beam_free"}), "oc_deepseek_v4_1_flash")
            self.assertEqual(study_loop._resolve_oc_model(pr, {"opencode_model": "oc_beam_free"}), "oc_deepseek_v4_1_flash")
            self.assertEqual(zen.fallback_model(), "deepseek-v4.1-flash")

            with mock.patch.object(pr, "load_settings", return_value={"opencode_model": "oc_beam_free"}):
                self.assertIsNone(reviewer._opencode_offload_model())
                self.assertIsNone(local_model.opencode_filter_model())
                self.assertEqual(explaincheck.director([], []), explaincheck.LIGHT)

            with mock.patch.object(zen, "go_call", side_effect=http_error(410, b"")):
                self.assertEqual(zen.go_complete("system", "user"), "")
            self.assertEqual(zen.fallback_model(), "")

    def test_a_contributor_model_is_only_used_when_asked_for(self):
        pr.OPENCODE_MODELS = {"oc_iceman_contributor_free": "iceman-contributor-free"}
        self.assertEqual(pr.load_settings()["opencode_model"], "")
        self.assertEqual(pr_bundle.pick_model(pr), "")
        self.assertEqual(director_deputy.resolve_model(pr, {}), "")
        self.assertEqual(study_loop._resolve_oc_model(pr, {}), "")
        self.assertEqual(pr_bundle.pick_model(pr, "oc_iceman_contributor_free"), "oc_iceman_contributor_free")
        self.assertEqual(director_deputy.resolve_model(pr, {"model": "oc_iceman_contributor_free"}), "oc_iceman_contributor_free")
        pr.OPENCODE_MODELS["oc_deepseek_v4_1_flash"] = "deepseek-v4.1-flash"
        self.assertEqual(pr.load_settings()["opencode_model"], "oc_deepseek_v4_1_flash")
        with mock.patch.object(pr, "load_settings", return_value={"opencode_model": "oc_iceman_contributor_free"}), \
             mock.patch.object(pr, "configured", return_value={"opencode": True}):
            self.assertEqual(pr_bundle.pick_model(pr), "oc_deepseek_v4_1_flash")
            self.assertEqual(director_deputy.resolve_model(pr, {}), "oc_deepseek_v4_1_flash")
            self.assertIsNone(reviewer._opencode_offload_model())
            self.assertIsNone(local_model.opencode_filter_model())
            self.assertEqual(explaincheck.director([], []), explaincheck.LIGHT)
        with mock.patch.object(pr, "MODELS", tuple(pr.OPENCODE_MODELS)), mock.patch.object(pr, "configured", return_value={"opencode": True}), \
             mock.patch.object(pr, "opencode_key", lambda: "k" * 20):
            self.assertEqual(mcp_models.default_model(pr), "oc_deepseek_v4_1_flash")

    def test_handle_post_async_queues_and_returns_job_id(self):
        with mock.patch.object(pr_bundle, "process_bundle", return_value={"ok": True, "applied": [], "skipped": [], "errors": []}):
            code, resp = pr_bundle.handle_post(pr, {"repo": "org/repo", "number": 42, "dump": "Fixed F1", "_user": "example-user"})
        self.assertEqual(code, 202)
        self.assertTrue(resp["queued"])
        self.assertTrue(resp["job_id"].startswith("bnd_"))
        self.assertEqual(resp["parser_model"], "oc_hy4_flash_free")


    def test_second_bundle_for_same_pr_is_refused_and_concurrency_is_bounded(self):
        release = threading.Event()

        def slow_bundle(pr_mod, repo, number, dump, user, agent=None, requested_model=""):
            release.wait(5)
            return {"ok": True, "applied": [], "skipped": [], "errors": []}

        def post(number):
            return pr_bundle.handle_post(pr, {"repo": "org/repo", "number": number, "dump": "Fixed F1", "_user": "example-user"})

        with mock.patch.object(pr_bundle, "process_bundle", side_effect=slow_bundle):
            code1, first = post(42)
            self.assertEqual(code1, 202)
            code2, again = post(42)
            self.assertEqual(code2, 409)
            self.assertTrue(again["already_running"])
            self.assertEqual(again["job_id"], first["job_id"])
            sync_code, _ = pr_bundle.handle_post(pr, {"repo": "org/repo", "number": 42, "dump": "Fixed F1", "sync": True})
            self.assertEqual(sync_code, 409)
            self.assertEqual(post(43)[0], 202)
            self.assertEqual(post(44)[0], 429)
            release.set()
            deadline = time.monotonic() + 3
            while pr_bundle._ACTIVE and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(pr_bundle._ACTIVE, {})
            self.assertEqual(post(42)[0], 202)

    def test_worker_releases_its_slot_when_marking_the_job_running_fails(self):
        real_store = pr_bundle._store_job

        def store(job_id, info):
            if info.get("state") == "running":
                raise RuntimeError("job store broke")
            return real_store(job_id, info)

        body = {"repo": "org/repo", "number": 42, "dump": "Fixed F1", "_user": "example-user"}
        with mock.patch.object(pr_bundle, "_store_job", side_effect=store),              mock.patch.object(pr_bundle, "process_bundle", return_value={"ok": True}):
            self.assertEqual(pr_bundle.handle_post(pr, body)[0], 202)
            deadline = time.monotonic() + 3
            while pr_bundle._ACTIVE and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(pr_bundle._ACTIVE, {})
            self.assertEqual(pr_bundle.handle_post(pr, body)[0], 202)

    def test_sync_bundle_releases_its_slot_after_a_failure(self):
        with mock.patch.object(pr_bundle, "process_bundle", side_effect=RuntimeError("model down")):
            code, _ = pr_bundle.handle_post(pr, {"repo": "org/repo", "number": 42, "dump": "Fixed F1", "sync": True})
        self.assertEqual(code, 502)
        self.assertEqual(pr_bundle._ACTIVE, {})
        with mock.patch.object(pr_bundle, "process_bundle", return_value={"ok": True}):
            code, _ = pr_bundle.handle_post(pr, {"repo": "org/repo", "number": 42, "dump": "Fixed F1", "sync": True})
        self.assertEqual(code, 200)


if __name__ == "__main__":
    unittest.main()
