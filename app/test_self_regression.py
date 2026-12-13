"""Self-regression suite for PR-Review-System and PR regression checks.

Pins every major production regression we fixed (incomplete-review false positives,
CodeGraph false cycles, lesson bloat) and verifies the PR regression analyzer &
`pr-review/regression` commit status gate end-to-end.
"""
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_pr_review as tp  # initializes test env before pr_review
del tp
import codegraph_store
import diffplan
import disproval
import gate
import learning
import opencode_context
import pr_review as pr
import prompts
import prose
import regression


SAMPLE_DELETED_TEST_DIFF = """diff --git a/app/test_auth.py b/app/test_auth.py
index 1111111..2222222 100644
--- a/app/test_auth.py
+++ b/app/test_auth.py
@@ -10,8 +10,3 @@ class AuthTests(unittest.TestCase):
-    def test_rejects_expired_token(self):
-        self.assertFalse(verify("expired"))
-        self.assertEqual(status(), 401)
-        self.assertIn("expired", last_error())
+    @unittest.skip("flaky")
+    def test_accepts_valid_token(self):
+        self.assertTrue(verify("ok"))
"""

SAMPLE_REMOVED_API_DIFF = """diff --git a/opencw/Services/Audio/AudioBus.cs b/opencw/Services/Audio/AudioBus.cs
index 1111111..2222222 100644
--- a/opencw/Services/Audio/AudioBus.cs
+++ b/opencw/Services/Audio/AudioBus.cs
@@ -12,6 +12,2 @@ public class AudioBus {
-    public void PlayAmbient(string id, float volume) {
-        _sink.Emit(id, volume);
-    }
+    public void PlayAmbientV2(string id, float volume, bool loop) {
+        _sink.Emit(id, volume, loop);
+    }
"""

SAMPLE_MOVED_TEST_DIFF = """diff --git a/app/test_old.py b/app/test_old.py
index 1111111..2222222 100644
--- a/app/test_old.py
+++ b/app/test_old.py
@@ -1,3 +1,0 @@
-def test_moved_case():
-    assert True
diff --git a/app/test_new.py b/app/test_new.py
index 1111111..2222222 100644
--- a/app/test_new.py
+++ b/app/test_new.py
@@ -1,0 +1,3 @@
+def test_moved_case():
+    assert True
"""


class TestPrRegressionAnalyzer(unittest.TestCase):
    def test_detects_deleted_skipped_and_weakened_tests(self):
        report = regression.analyze_pr("o/a", SAMPLE_DELETED_TEST_DIFF, summary={})
        self.assertEqual(report["risk"], "high")
        self.assertEqual(len(report["removed_tests"]), 1)
        self.assertEqual(report["removed_tests"][0]["symbol"], "test_rejects_expired_token")
        self.assertEqual(len(report["skipped_tests"]), 1)
        self.assertEqual(len(report["weakened_tests"]), 1)
        self.assertTrue(report["blocking_reasons"])

        state, desc = regression.status_for(report)
        self.assertEqual(state, "failure")
        self.assertIn("Regression risk:", desc)

        block = regression.format_prompt_block(report)
        self.assertIn("<regression_signals>", block)
        self.assertIn("test_rejects_expired_token", block)
        self.assertIn("Skipped test:", block)

    def test_moved_test_across_files_is_not_flagged_as_deleted(self):
        report = regression.analyze_pr("o/a", SAMPLE_MOVED_TEST_DIFF, summary={})
        self.assertEqual(report["removed_tests"], [])
        self.assertEqual(report["blocking_reasons"], [])
        state, _ = regression.status_for(report)
        self.assertEqual(state, "success")

    def test_jsx_onskip_prop_is_not_flagged_as_skipped_test(self):
        diff = (
            "diff --git a/ui/RecordsWorkspace.filter.test.tsx b/ui/RecordsWorkspace.filter.test.tsx\n"
            "--- a/ui/RecordsWorkspace.filter.test.tsx\n"
            "+++ b/ui/RecordsWorkspace.filter.test.tsx\n"
            "@@ -10,0 +11,2 @@\n"
            "+{tour && <OnboardingTour steps={[]} onNext={() => {}} onBack={() => {}} onSkip={() => {}} />}\n"
        )
        report = regression.analyze_pr("o/a", diff, summary={})
        self.assertEqual(report["skipped_tests"], [])
        self.assertEqual(report["blocking_reasons"], [])
        self.assertEqual(report["risk"], "low")
        # xUnit [Fact(Skip = "...")] must still match
        xunit_diff = (
            "diff --git a/tests/FooTests.cs b/tests/FooTests.cs\n"
            "--- a/tests/FooTests.cs\n"
            "+++ b/tests/FooTests.cs\n"
            "@@ -1,0 +1,1 @@\n"
            "+[Fact(Skip = \"flaky\")]\n"
        )
        self.assertEqual(len(regression.analyze_pr("o/a", xunit_diff, summary={})["skipped_tests"]), 1)

    def test_removed_public_api_with_unedited_codegraph_callers_blocks(self):
        fake_summary = {
            "files": [
                "opencw/Services/Audio/AudioBus.cs",
                "opencw/scripts/Player/Footsteps.cs",
                "opencw/scripts/World/WeatherAudio.cs",
            ],
            "file_symbols": {
                "opencw/Services/Audio/AudioBus.cs": 10,
                "opencw/scripts/Player/Footsteps.cs": 8,
                "opencw/scripts/World/WeatherAudio.cs": 8,
            },
            "file_internal": {},
            "file_edges": [
                ("opencw/scripts/Player/Footsteps.cs", "opencw/Services/Audio/AudioBus.cs", "calls_unique", 3),
                ("opencw/scripts/World/WeatherAudio.cs", "opencw/Services/Audio/AudioBus.cs", "calls_unique", 2),
            ],
        }
        report = regression.analyze_pr("o/a", SAMPLE_REMOVED_API_DIFF, summary=fake_summary)
        self.assertEqual(len(report["removed_with_callers"]), 1)
        self.assertEqual(report["removed_with_callers"][0]["symbol"], "PlayAmbient")
        self.assertEqual(report["removed_with_callers"][0]["external_caller_count"], 2)
        # Advisory (does not block CI on its own, since compiler/tests verify moved/renamed symbols)
        state, desc = regression.status_for(report)
        self.assertEqual(state, "success")
        self.assertIn("PlayAmbient", desc)

        # Moved public API across files in the same PR must not be flagged as removed at all
        moved_diff = SAMPLE_REMOVED_API_DIFF + (
            "diff --git a/opencw/Services/Audio/AudioBusExt.cs b/opencw/Services/Audio/AudioBusExt.cs\n"
            "--- /dev/null\n"
            "+++ b/opencw/Services/Audio/AudioBusExt.cs\n"
            "@@ -0,0 +1,2 @@\n"
            "+public void PlayAmbient(string id, float volume) {}\n"
        )
        moved_rep = regression.analyze_pr("o/a", moved_diff, summary=fake_summary)
        self.assertEqual(moved_rep["removed_with_callers"], [])

    def test_save_load_route_and_gate_statuses_for(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        with mock.patch.object(pr, "DATA", tmp), mock.patch.object(pr, "REPOS", ["o/a"]):
            repo = "o/a"
            # Unreviewed PR has no saved report -> gate.statuses_for must NOT emit pr-review/regression
            row = {"repo": repo, "number": 42, "sha": "abc1234", "draft": False, "checks": "success", "not_ready": []}
            ctxs = [c for c, _, _ in gate.statuses_for(row)]
            self.assertNotIn(regression.STATUS, ctxs)

            # Save a report -> gate.statuses_for includes pr-review/regression and GET route returns 200
            rep = regression.analyze_pr(repo, SAMPLE_DELETED_TEST_DIFF, summary={})
            regression.save(repo, 42, "abc1234", rep)
            ctxs_after = dict((c, s) for c, s, _ in gate.statuses_for(row))
            self.assertEqual(ctxs_after.get(regression.STATUS), "failure")

            code, payload = regression.get_route(f"repo={repo}&number=42&sha=abc1234")
            self.assertEqual(code, 200)
            self.assertEqual(payload["status"], "failure")

    def test_prune_removes_old_reports_of_closed_prs_only_once_a_day(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        old = time.time() - 61 * 86400
        with mock.patch.object(pr, "DATA", tmp), mock.patch.dict(pr.PRS, {"at": 1.0, "errors": {}, "data": [{"repo": "o/a", "number": 1}]}), mock.patch.object(regression, "_LAST_PRUNE", 0.0):
            for n in (1, 2, 3):
                regression.save("o/a", n, "s", {"x": 1})
                os.utime(regression._path("o/a", n), (old, old))
            self.assertEqual(regression.prune(now=time.time() + 90000), 2)
            self.assertTrue(regression._path("o/a", 1).is_file())
            self.assertFalse(regression._path("o/a", 2).exists())
            self.assertEqual(regression.prune(now=time.time() + 90001), 0)
        with mock.patch.object(pr, "DATA", tmp), mock.patch.dict(pr.PRS, {"at": 1.0, "errors": {"o/a": "x"}, "data": []}), mock.patch.object(regression, "_LAST_PRUNE", 0.0):
            regression.save("o/a", 4, "s", {"x": 1})
            os.utime(regression._path("o/a", 4), (old, old))
            self.assertEqual(regression.prune(now=time.time() + 90000), 0)
        with mock.patch.object(pr, "DATA", tmp), mock.patch.dict(pr.PRS, {"at": 1.0, "errors": {}, "limited": {"o/a"}, "data": []}), mock.patch.object(regression, "_LAST_PRUNE", 0.0):
            self.assertEqual(regression.prune(now=time.time() + 90000), 0)
            self.assertTrue(regression._path("o/a", 4).is_file())


class TestSystemSelfRegressions(unittest.TestCase):
    def test_generated_and_binary_assets_are_classified_and_never_uncovered(self):
        for path in ("opencw/Foo.cs.uid", "assets/tex.png.import", "vendor/Lib.nupkg", "bin/native.dll", "game.pck"):
            self.assertTrue(
                bool(diffplan.GENERATED_CODE.search(path) or diffplan.BINARY_ASSET.search(path)),
                path,
            )

    def test_ship_verdict_with_trailing_note_is_never_unlisted(self):
        self.assertEqual(prose.unlisted("Ship.\n", []), 0)
        self.assertEqual(prose.unlisted("Ship: all checks verified.\n", []), 0)
        self.assertEqual(prose.unlisted("**Ship.** Everything looks solid.\n", []), 0)

    def test_prompt_includes_regression_instructions(self):
        self.assertIn("regressions", prompts.SYSTEM.lower())
        self.assertIn("<regression_signals>", prompts.SYSTEM)

    def test_lesson_budget_and_commit_fix_disproval_scoping(self):
        self.assertLessEqual(learning.LESSONS_MAX_CHARS, 2400)
        self.assertLessEqual(learning.MAX_PROMPT_LESSONS, 8)
        self.assertTrue(disproval.COMMIT_FIX_RE.search("Fixed in pushed commit abc1234"))

    def test_codegraph_summary_version_and_false_cycle_filters(self):
        self.assertGreaterEqual(codegraph_store.SUMMARY_VERSION, 4)
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE files (path TEXT)")
        db.execute("CREATE TABLE nodes (id TEXT, file_path TEXT, name TEXT, kind TEXT, qualified_name TEXT)")
        db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
        db.executemany("INSERT INTO files VALUES (?)", [("a/IFoo.cs",), ("b/Foo.cs",), ("c/Ns.cs",)])
        db.executemany("INSERT INTO nodes VALUES (?, ?, ?, ?, ?)", [
            ("i", "a/IFoo.cs", "IFoo", "interface", "App::IFoo"),
            ("im", "a/IFoo.cs", "DoWork", "method", "App::IFoo::DoWork"),
            ("caller", "a/IFoo.cs", "Run", "method", "App::Caller::Run"),
            ("c", "b/Foo.cs", "Foo", "class", "App::Foo"),
            ("cm", "b/Foo.cs", "DoWork", "method", "App::Foo::DoWork"),
            ("ns", "c/Ns.cs", "App.Services", "namespace", "App.Services"),
        ])
        db.executemany("INSERT INTO edges VALUES (?, ?, ?)", [
            ("i", "im", "contains"),
            ("c", "cm", "contains"),
            ("c", "i", "implements"),
            ("caller", "cm", "calls"),
            ("c", "ns", "imports"),
        ])
        s = codegraph_store.build_file_summary(db)
        self.assertEqual(s["pruned_iface_calls"], 1)
        self.assertEqual(s["pruned_namespace_imports"], 1)
        self.assertEqual(codegraph_store.audit_from_summary(s)["summary"]["file_cycles"], 0)
        db.close()


class TestOpenCodeFalsePositiveGuards(unittest.TestCase):
    def test_build_context_packs_folder_listings_referenced_scripts_and_hunk_context(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        (tmp / "PluginEditTool" / "packaging").mkdir(parents=True)
        (tmp / "PluginEditTool" / "README.md").write_text("# PluginEditTool\n", encoding="utf-8")
        (tmp / "PluginEditTool" / "LICENSE").write_text("MIT\n", encoding="utf-8")
        (tmp / ".github" / "scripts").mkdir(parents=True)
        (tmp / ".github" / "scripts" / "pinned-zlib.sh").write_text("echo ZLIB_SRC=/tmp/zlib >> \"$GITHUB_ENV\"\n", encoding="utf-8")
        (tmp / "PluginEditTool" / "packaging" / "package-linux.sh").write_text(
            "#!/usr/bin/env bash\nsource .github/scripts/pinned-zlib.sh\ncmake -DZLIB_SRC=\"$ZLIB_SRC\"\n",
            encoding="utf-8",
        )
        diff = (
            "diff --git a/PluginEditTool/packaging/package-linux.sh b/PluginEditTool/packaging/package-linux.sh\n"
            "--- a/PluginEditTool/packaging/package-linux.sh\n"
            "+++ b/PluginEditTool/packaging/package-linux.sh\n"
            "@@ -1,2 +1,3 @@\n"
            " #!/usr/bin/env bash\n"
            "+source .github/scripts/pinned-zlib.sh\n"
            "+cmake -DZLIB_SRC=\"$ZLIB_SRC\"\n"
        )
        ctx = opencode_context.build_context(tmp, diff, {"files": [("PluginEditTool/packaging/package-linux.sh", 3, 0)]})
        self.assertIn("<folder_listings>", ctx)
        self.assertIn("README.md", ctx)
        self.assertIn("LICENSE", ctx)
        self.assertIn("<referenced_files>", ctx)
        self.assertIn("pinned-zlib.sh", ctx)
        self.assertIn("ZLIB_SRC=/tmp/zlib", ctx)
        self.assertIn("<changed_file_context>", ctx)

    def test_filter_inferred_drops_false_missing_file_and_caps_inferred_to_low(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        (tmp / "PluginEditTool").mkdir(parents=True)
        (tmp / "PluginEditTool" / "README.md").write_text("hello", encoding="utf-8")

        part_text = (
            "Fix first.\n\n"
            "1. [inferred] `PluginEditTool/packaging/deb.sh:10` — `README.md` does not exist in PluginEditTool.\n\n"
            "2. [inferred] `PluginEditTool/web/src/Shell.tsx:40` — I could not open `RecordsWorkspace.tsx` to verify wiring.\n\n"
            "3. [verified] `PluginEditTool/web/src/App.tsx:22` — Null dereference when `row` is empty.\n"
        )
        items = [
            {"path": "PluginEditTool/packaging/deb.sh", "line": 10, "severity": "high", "kind": "correctness", "title": "README.md is missing"},
            {"path": "PluginEditTool/web/src/Shell.tsx", "line": 40, "severity": "high", "kind": "correctness", "title": "RecordsWorkspace wiring unverified"},
            {"path": "PluginEditTool/web/src/App.tsx", "line": 22, "severity": "high", "kind": "correctness", "title": "Null dereference when row is empty"},
        ]
        kept, flags, dropped, downgraded = opencode_context.filter_inferred_findings(
            items, [part_text], [0, 0, 0], work=tmp, has_checkout=False,
        )
        self.assertEqual(dropped, 1)
        self.assertEqual(downgraded, 1)
        self.assertEqual(flags, [False, True, True])
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0]["severity"], "low")
        self.assertEqual(kept[1]["severity"], "high")
        self.assertIn("Precision rules", prompts.OPENCODE_PRECISION_RULES)

    def test_untrusted_public_fork_never_checks_out_code_on_server(self):
        import blocking
        import reviewer
        with mock.patch.object(blocking, "authorized", side_effect=lambda repo, login: login == "maintainer"):
            # External fork by stranger -> untrusted (must skip checkout)
            self.assertTrue(reviewer.is_untrusted_fork(
                "example-org/example-engine",
                {"head": {"ref": "evil", "repo": {"full_name": "attacker/godot"}}, "user": {"login": "attacker"}},
            ))
            # Deleted fork -> untrusted
            self.assertTrue(reviewer.is_untrusted_fork(
                "example-org/example-engine",
                {"head": {"ref": "evil", "repo": None}, "user": {"login": "attacker"}},
            ))
            # Fork by repo maintainer -> trusted
            self.assertFalse(reviewer.is_untrusted_fork(
                "example-org/example-engine",
                {"head": {"ref": "fix", "repo": {"full_name": "maintainer/godot"}}, "user": {"login": "maintainer"}},
            ))
            # Same-repo branch -> trusted
            self.assertFalse(reviewer.is_untrusted_fork(
                "example-org/example-engine",
                {"head": {"ref": "fix", "repo": {"full_name": "example-org/example-engine"}}, "user": {"login": "stranger"}},
            ))

    def test_renamed_test_is_not_flagged_as_deleted_regression(self):
        diff = (
            "diff --git a/tests/test_previs.cpp b/tests/test_previs.cpp\n"
            "--- a/tests/test_previs.cpp\n"
            "+++ b/tests/test_previs.cpp\n"
            "@@ -10,4 +10,4 @@\n"
            '-TEST_CASE("old previs title", "[previs]") {\n'
            '+TEST_CASE("new previs title with clearer wording", "[previs]") {\n'
            "     REQUIRE(true);\n"
            " }\n"
        )
        rep = regression.analyze_pr("example-org/example-tools", diff, summary={})
        self.assertEqual(rep["removed_tests"], [])
        self.assertEqual(rep["blocking_reasons"], [])
        self.assertEqual(regression.status_for(rep)[0], "success")

    def test_apply_does_not_re_resolve_finding_already_rejected_by_fixcheck_on_same_sha(self):
        import findings
        sha = "51275a34d6f437520eeb936123b0f53fecf5880a"
        store = {
            "findings": [{
                "id": "F6",
                "path": "src/psg.cpp",
                "line": 55,
                "severity": "medium",
                "kind": "security",
                "title": "Unguarded write",
                "status": "open",
                "checked": sha,
                "raised": "3097008c",
                "history": [{"sha": sha, "status": "open", "note": "Claude did not confirm the fix.", "at": 100}],
            }],
            "rounds": [],
        }
        result = {"previous": [{"id": "F6", "status": "resolved", "note": "Looks fixed."}], "new": []}
        updated, _ = findings.apply(store, result, sha, "low", now=200)
        self.assertEqual(updated["findings"][0]["status"], "open")

    def test_ready_unknown_checks_distinguishes_cancelled_from_waiting_base(self):
        import ready
        base_row = {"repo": "example-org/example-tools", "number": 2108, "sha": "abc1234", "draft": False, "checks": "unknown"}
        r_cancel = ready.evaluate(dict(base_row, checks_reason="cancelled"), "low", explanations_verified=True, verified_sources={})
        self.assertIn("cancelled", r_cancel["why"].lower())
        self.assertNotIn("merge the base", r_cancel["why"].lower())
        r_unreadable = ready.evaluate(dict(base_row, checks_reason="unreadable"), "low", explanations_verified=True, verified_sources={})
        self.assertIn("could not be read", r_unreadable["why"].lower())
        self.assertNotIn("merge the base", r_unreadable["why"].lower())

    def test_github_read_allows_branch_filter_jobs_and_logs(self):
        import mcp_review
        self.assertIsNotNone(mcp_review.GITHUB_READ.match("/repos/example-org/example-tools/actions/runs?branch=feat/my-branch&per_page=10"))
        self.assertIsNotNone(mcp_review.GITHUB_READ.match("/repos/example-org/example-tools/actions/runs/123456/jobs"))
        self.assertIsNotNone(mcp_review.GITHUB_READ.match("/repos/example-org/example-tools/actions/jobs/987654/logs"))
        self.assertIsNotNone(mcp_review.JOB_LOGS_RE.match("/repos/example-org/example-tools/actions/jobs/987654/logs"))

    def test_fixcheck_base_of_ignores_resolve_request_and_sort_out_includes_requested(self):
        import fixcheck
        old_sha = "1111111111111111111111111111111111111111"
        new_sha = "2222222222222222222222222222222222222222"
        f = {
            "id": "F3",
            "path": "src/Bridge.cs",
            "line": 666,
            "status": "open",
            "raised": old_sha,
            "resolve_requested": new_sha,
            "history": [
                {"sha": old_sha, "status": "open", "note": "", "at": 100},
                {"sha": new_sha, "status": "open", "note": "example-user says this is fixed; the fix check confirms it against the code", "at": 200},
            ],
        }
        self.assertEqual(fixcheck.base_of(f), old_sha)
        # Even if diff did not touch src/Bridge.cs (fix in helper file), resolve_requested forces inclusion
        first, pending = fixcheck.sort_out("o/a", new_sha, [("sonnet", f)], {old_sha: {"src/Helper.cs"}})
        self.assertEqual(len(first), 1)
        self.assertEqual(pending, [])

    def test_regression_status_names_test_and_board_comment_shows_regression(self):
        import board
        report = regression.analyze_pr("o/a", SAMPLE_DELETED_TEST_DIFF, summary={})
        state, desc = regression.status_for(report)
        self.assertEqual(state, "failure")
        self.assertIn("test_auth.py", desc)
        self.assertIn("test_rejects_expired_token", desc)
        ctx = {
            "entries": [{"sha": "abc1234", "at": 100, "key": "k"}],
            "rows": [],
            "open": [],
            "waiting": None,
            "latest": {},
            "held": {},
            "draft": None,
            "updated": 100,
            "fix": {},
            "regression": report,
        }
        line = board.status_line(ctx)
        self.assertIn("**Regression risk**", line)
        self.assertIn("test_auth.py", line)

    def test_architecture_spaghetti_bloat_warnings_and_prompt_guard(self):
        self.assertIn("spaghetti code", prompts.SYSTEM.lower())
        self.assertIn("circular dependencies", prompts.SYSTEM.lower())
        big_lines = "\n".join(f"+    public void Extra{i}() {{}}" for i in range(420))
        diff = f"diff --git a/opencw/BigMonolith.cs b/opencw/BigMonolith.cs\n--- a/opencw/BigMonolith.cs\n+++ b/opencw/BigMonolith.cs\n@@ -1,1 +1,421 @@\n{big_lines}\n"
        rep = regression.analyze_pr("o/a", diff, summary={})
        self.assertEqual(rep["blocking_reasons"], [])
        self.assertTrue(any(w["kind"] == "monolith_growth" for w in rep["arch_warnings"]))
        block = regression.format_prompt_block(rep)
        self.assertIn("Architecture / spaghetti risk", block)

    def test_upheld_disproval_auto_activates_without_owner_and_agent_can_resolve(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        with mock.patch.object(pr, "DATA", tmp), mock.patch.object(pr, "REPOS", ["o/a"]):
            store = learning.load()
            item = learning.new_item(store, "lesson text", "disproval", "candidate", "agent:worker", ["src/**"], repo="o/a")
            item["protected"] = True
            item["finding_kind"] = "correctness"
            item["disproval"] = {"scope": "pr", "repo": "o/a", "pr": 10, "model": "sonnet", "finding": "F1", "title": "Bug", "severity": "medium", "kind": "correctness", "comment_url": "https://github.com/o/a/pull/10#issuecomment-1"}
            learning.save(store)
            changed = disproval.after_check([("https://github.com/o/a/pull/10#issuecomment-1", "upheld")])
            self.assertEqual(changed, 1)
            reloaded = learning.load()["items"][0]
            self.assertEqual(reloaded["status"], "active")
            self.assertEqual(reloaded["approved_by"], "explaincheck")
            # Agent tokens may now request server-side fixcheck resolve
            with mock.patch.object(pr, "MODELS", ["sonnet"]):
                req = disproval.check_request({"repo": "o/a", "number": 10, "model": "sonnet", "id": "F1", "action": "resolve", "agent": "worker"})
                self.assertEqual(req[4], "resolve")

    def test_ci_live_inspects_direct_and_mirror_jobs_steps_and_errors(self):
        import ci_live
        import json as _json
        import mcp_review

        # Verify review_ci_status is registered in MCP tools
        tool_names = [t["name"] for t in mcp_review.TOOLS]
        self.assertIn("review_ci_status", tool_names)

        sha = "abcdef1234567890"
        def fake_gh(path, *a, **k):
            if path.endswith("/actions/runs/9001/jobs?per_page=100"):
                return _json.dumps({"jobs": [
                    {
                        "id": 501,
                        "name": "Linux Native Tests",
                        "status": "in_progress",
                        "conclusion": None,
                        "html_url": "https://github.com/o/a-ci/actions/runs/9001/job/501",
                        "steps": [
                            {"number": 1, "name": "Checkout", "status": "completed", "conclusion": "success"},
                            {"number": 2, "name": "Run Catch2 tests", "status": "in_progress", "conclusion": None},
                        ],
                    },
                    {
                        "id": 502,
                        "name": "Windows Build",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": "https://github.com/o/a-ci/actions/runs/9001/job/502",
                        "steps": [
                            {"number": 1, "name": "Compile", "status": "completed", "conclusion": "failure"},
                        ],
                    },
                ]})
            if path == "/repos/o/a-ci/actions/jobs/502/logs":
                return "Building...\nerror C2065: 'foo': undeclared identifier\nProcess completed with exit code 1.\n"
            if path.startswith("/repos/o/a/actions/runs"):
                return _json.dumps({"workflow_runs": []})
            return _json.dumps({})

        def fake_pages(path, key):
            if key == "statuses":
                return [{"context": "public-ci/native", "state": "pending", "description": "Running",
                         "target_url": "https://github.com/o/a-ci/actions/runs/9001"}]
            return []

        with mock.patch.object(pr, "REPOS", ["o/a"]), \
             mock.patch.object(pr, "gh", side_effect=fake_gh), \
             mock.patch.object(pr, "gh_keyed_pages", side_effect=fake_pages):
            ci_live.CACHE.clear()
            res = ci_live.inspect("o/a", 42, sha=sha, include_logs=True, refresh=True)
            self.assertEqual(res["overall"], "failure")
            self.assertTrue(res["running"])
            self.assertEqual(res["summary"]["running"], 1)
            self.assertEqual(res["summary"]["failed"], 1)
            self.assertEqual(res["jobs"][0]["current_step"], "Run Catch2 tests")
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("error C2065", res["errors"][0]["excerpt"])


    def _ci_fakes(self, gate=None):
        import json as _json
        calls = {"logs": 0, "statuses": 0}
        sha = "abcdef1234567890"

        def fake_gh(path, *a, **k):
            if path.endswith("/actions/runs/9001/jobs?per_page=100"):
                return _json.dumps({"jobs": [{"id": 502, "name": "Windows Build", "status": "completed", "conclusion": "failure",
                                              "steps": [{"number": 1, "name": "Compile", "status": "completed", "conclusion": "failure"}]},
                                             {"id": 503, "name": "Live", "status": "in_progress", "conclusion": "failure", "steps": []}]})
            if "/actions/jobs/" in path:
                calls["logs"] += 1
                return "error C2065: undeclared"
            return _json.dumps({"workflow_runs": []})

        def fake_pages(path, key):
            if key == "statuses":
                calls["statuses"] += 1
                if gate:
                    gate["entered"].set()
                    gate["release"].wait(5)
                return [{"context": "public-ci/native", "state": "failure", "target_url": "https://github.com/o/a-ci/actions/runs/9001"}]
            return []

        return sha, calls, mock.patch.object(pr, "gh", side_effect=fake_gh), mock.patch.object(pr, "gh_keyed_pages", side_effect=fake_pages)

    def test_ci_live_reuses_log_of_completed_job_only(self):
        import ci_live
        sha, calls, gh, pages = self._ci_fakes()
        with mock.patch.object(pr, "REPOS", ["o/a"]), gh, pages, mock.patch.object(ci_live, "REFRESH_FLOOR", 0):
            ci_live.CACHE.clear()
            ci_live.LOG_CACHE.clear()
            first = ci_live.inspect("o/a", 42, sha=sha, refresh=True)
            ci_live.inspect("o/a", 42, sha=sha, refresh=True)
            self.assertEqual(calls["statuses"], 2)
            self.assertEqual(calls["logs"], 3)
            self.assertIn("error C2065", first["errors"][0]["excerpt"])
            self.assertEqual(list(ci_live.LOG_CACHE), [("o/a-ci", 502)])

    def test_ci_live_log_cache_is_bounded(self):
        import ci_live
        with mock.patch.object(ci_live, "LOG_CACHE_MAX", 2), mock.patch.object(ci_live, "fetch_job_log", return_value="x"):
            ci_live.LOG_CACHE.clear()
            for jid in (1, 2, 3):
                ci_live._job_excerpt({"repo": "o/a", "id": jid, "status": "completed"})
            self.assertEqual(list(ci_live.LOG_CACHE), [("o/a", 2), ("o/a", 3)])

    def test_ci_live_refresh_is_ignored_inside_the_floor(self):
        import ci_live
        sha, calls, gh, pages = self._ci_fakes()
        with mock.patch.object(pr, "REPOS", ["o/a"]), gh, pages:
            ci_live.CACHE.clear()
            ci_live.LOG_CACHE.clear()
            ci_live.inspect("o/a", 42, sha=sha, refresh=True)
            ci_live.inspect("o/a", 42, sha=sha, refresh=True)
            self.assertEqual(calls["statuses"], 1)
            key = ("o/a", 42, sha, True)
            at, payload = ci_live.CACHE[key]
            ci_live.CACHE[key] = (at - ci_live.REFRESH_FLOOR - 1, payload)
            ci_live.inspect("o/a", 42, sha=sha, refresh=True)
            self.assertEqual(calls["statuses"], 2)

    def _ci_wait_probe(self, flight):
        import threading
        entered_wait = threading.Semaphore(0)
        real_wait = flight.done.wait

        def probe(timeout=None):
            entered_wait.release()
            return real_wait(timeout)

        flight.done.wait = probe
        return entered_wait

    def test_ci_live_concurrent_inspects_share_one_fetch(self):
        import ci_live
        import threading
        import time
        gate = {"entered": threading.Event(), "release": threading.Event()}
        self.addCleanup(gate["release"].set)
        sha, calls, gh, pages = self._ci_fakes(gate)
        key = ("o/a", 42, sha, True)
        results = []
        with mock.patch.object(pr, "REPOS", ["o/a"]), gh, pages:
            ci_live.CACHE.clear()
            ci_live.LOG_CACHE.clear()
            run = lambda: results.append(ci_live.inspect("o/a", 42, sha=sha, refresh=True))
            threads = [threading.Thread(target=run, daemon=True) for _ in range(3)]
            threads[0].start()
            self.assertTrue(gate["entered"].wait(5))
            waits = self._ci_wait_probe(ci_live.INFLIGHT[key])
            for th in threads[1:]:
                th.start()
            for _ in threads[1:]:
                self.assertTrue(waits.acquire(timeout=5))
            time.sleep(0.3)
            self.assertTrue(all(th.is_alive() for th in threads))
            self.assertEqual(calls["statuses"], 1)
            gate["release"].set()
            for th in threads:
                th.join(10)
            self.assertFalse(any(th.is_alive() for th in threads))
            self.assertEqual(calls["statuses"], 1)
            self.assertEqual(len(results), 3)
            self.assertTrue(all(r is results[0] for r in results))
            self.assertEqual(ci_live.INFLIGHT, {})

    def test_ci_live_leader_failure_reaches_follower_and_is_not_cached(self):
        import ci_live
        import threading
        boom = RuntimeError("github read failed")
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        attempts = []

        def fake_fetch(repo, number, head, include_logs):
            attempts.append(head)
            if len(attempts) == 1:
                entered.set()
                release.wait(5)
                raise boom
            return {"overall": "success"}

        sha = "abcdef1234567890"
        leader_out, follower_out = [], []

        def call(out):
            try:
                out.append(ci_live.inspect("o/a", 42, sha=sha, refresh=True))
            except Exception as exc:
                out.append(exc)

        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(ci_live, "_inspect_fetch", side_effect=fake_fetch):
            ci_live.CACHE.clear()
            leader = threading.Thread(target=call, args=(leader_out,), daemon=True)
            leader.start()
            self.assertTrue(entered.wait(5))
            waits = self._ci_wait_probe(ci_live.INFLIGHT[("o/a", 42, sha, True)])
            follower = threading.Thread(target=call, args=(follower_out,), daemon=True)
            follower.start()
            self.assertTrue(waits.acquire(timeout=5))
            release.set()
            leader.join(5)
            follower.join(5)
            self.assertFalse(leader.is_alive() or follower.is_alive())
            self.assertIs(leader_out[0], boom)
            self.assertIs(follower_out[0], boom)
            self.assertEqual(ci_live.INFLIGHT, {})
            self.assertEqual(ci_live.inspect("o/a", 42, sha=sha, refresh=True), {"overall": "success"})
            self.assertEqual(len(attempts), 2)

    def test_ci_live_follower_wait_timeout_leaves_the_leader_running(self):
        import ci_live
        import threading
        gate = {"entered": threading.Event(), "release": threading.Event()}
        self.addCleanup(gate["release"].set)
        sha, calls, gh, pages = self._ci_fakes(gate)
        key = ("o/a", 42, sha, True)
        leader_out = []
        with mock.patch.object(pr, "REPOS", ["o/a"]), gh, pages, mock.patch.object(ci_live, "FOLLOWER_WAIT_SEC", 0.05):
            ci_live.CACHE.clear()
            leader = threading.Thread(target=lambda: leader_out.append(ci_live.inspect("o/a", 42, sha=sha, refresh=True)), daemon=True)
            leader.start()
            self.assertTrue(gate["entered"].wait(5))
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                ci_live.inspect("o/a", 42, sha=sha, refresh=True)
            self.assertIn(key, ci_live.INFLIGHT)
            gate["release"].set()
            leader.join(10)
            self.assertFalse(leader.is_alive())
            self.assertEqual(len(leader_out), 1)
            self.assertEqual(ci_live.INFLIGHT, {})
            self.assertEqual(calls["statuses"], 1)

    def test_ci_live_follower_rejects_a_leader_aborted_without_a_result(self):
        import ci_live
        import threading
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def fake_fetch(repo, number, head, include_logs):
            entered.set()
            release.wait(5)
            raise SystemExit("aborted")

        sha = "abcdef1234567890"
        leader_out, follower_out = [], []

        def call(out):
            try:
                out.append(ci_live.inspect("o/a", 42, sha=sha, refresh=True))
            except BaseException as exc:
                out.append(exc)

        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(ci_live, "_inspect_fetch", side_effect=fake_fetch):
            ci_live.CACHE.clear()
            leader = threading.Thread(target=call, args=(leader_out,), daemon=True)
            leader.start()
            self.assertTrue(entered.wait(5))
            waits = self._ci_wait_probe(ci_live.INFLIGHT[("o/a", 42, sha, True)])
            follower = threading.Thread(target=call, args=(follower_out,), daemon=True)
            follower.start()
            self.assertTrue(waits.acquire(timeout=5))
            release.set()
            leader.join(5)
            follower.join(5)
            self.assertFalse(leader.is_alive() or follower.is_alive())
            self.assertIsInstance(follower_out[0], RuntimeError)
            self.assertIn("without a result", str(follower_out[0]))
            self.assertEqual(ci_live.INFLIGHT, {})


if __name__ == "__main__":
    unittest.main()
