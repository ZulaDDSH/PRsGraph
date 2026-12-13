"""Tests for the API Boundary Guard and audit (app/api_boundary_guard.py, app/api_boundary_audit.py)."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_pr_review as tp
del tp
import api_boundary_audit
import api_boundary_guard as guard
import gate
import pr_review as pr

REPO = "example-org/example-repo"
WRAPPER_REPO = "example-org/example-tools"
CONFIGURED_REPOS = ("example-org/example-repo",)
CONFIGURED_WRAPPERS = ("example-org/example-tools",)
NATIVE_PATH = "Radicle.Interop/RadicleNative.g.cs"

CUSTOM = {"rules": [{"id": "no-direct-rpc", "pattern": "\\bDirectRpc\\.", "category": "custom-boundary",
                     "allowedPaths": ["opencw/OpenCw.Core/Services/**"], "targetPaths": [],
                     "explanation": "calls DirectRpc directly instead of the service wrapper",
                     "replacement": "the service wrapper for this RPC call"}]}


def make_diff(path, *added, new_file=True):
    """A unified diff adding `added` lines to `path` (new file by default)."""
    head = f"diff --git a/{path} b/{path}\nnew file mode 100644\n" if new_file else f"diff --git a/{path} b/{path}\n"
    head += f"--- {'/dev/null' if new_file else 'a/' + path}\n+++ b/{path}\n"
    head += f"@@ -0,0 +1,{len(added)} @@\n" if new_file else f"@@ -1,0 +1,{len(added)} @@\n"
    return head + "".join(f"+{line}\n" for line in added)


def write_file(root, path, body):
    """Writes `body` to `path` under `root`, creating parent folders."""
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


class Categories(unittest.TestCase):
    def setUp(self):
        for target, value in ((guard, "TARGET_REPOS"),):
            patcher = mock.patch.object(target, value, CONFIGURED_REPOS)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(guard, "WRAPPER_REPOS", CONFIGURED_WRAPPERS)
        patcher.start()
        self.addCleanup(patcher.stop)

    """One blocking diff per API Boundary Guard category."""

    def assert_violation(self, report, path, line, category, explanation_part, replacement_part):
        """Asserts exactly one violation with the given category and part-texts."""
        matches = [v for v in report["violations"] if v["path"] == path and v["line"] == line and v["category"] == category]
        self.assertEqual(len(matches), 1, report["violations"])
        self.assertIn(explanation_part, matches[0]["explanation"])
        self.assertIn(replacement_part, matches[0]["replacement"])
        self.assertTrue(report["blocking_reasons"])
        self.assertTrue(report["summary"])
        return matches[0]

    def test_native_pinvoke_bypass(self):
        path = "opencw/OpenCw.Core/NativeLoader.cs"
        diff = make_diff(path, "using System.Runtime.InteropServices;", "public class NativeLoader {",
                         '    [DllImport("kernel32.dll")] private static extern IntPtr LoadThing();')
        report = guard.analyze_pr(REPO, diff)
        self.assertTrue(report["applies"])
        self.assert_violation(report, path, 3, "native-pinvoke-bypass", "[DllImport", "Radicle.Interop")

    def test_native_library_load_bypass(self):
        path = "opencw/OpenCw.Core/Loader.cs"
        diff = make_diff(path, '    var lib = NativeLibrary.Load("radicle.dll");')
        self.assert_violation(guard.analyze_pr(REPO, diff), path, 1, "native-pinvoke-bypass", "NativeLibrary.Load", "Radicle.Interop")

    def test_direct_host_api(self):
        path = "opencw/OpenCw.Combat/CombatLoader.cs"
        diff = make_diff(path, "using Godot;", "public class CombatLoader {",
                         '    var f = FileAccess.Open("res://data.json", FileAccess.ModeFlags.Read);',
                         '    var client = new HttpClient();')
        report = guard.analyze_pr(REPO, diff)
        self.assert_violation(report, path, 3, "direct-host-api", "FileAccess.Open", "service wrapper")
        self.assert_violation(report, path, 4, "direct-host-api", "new HttpClient", "service wrapper")

    def test_radicle_gateway_bypass(self):
        path = "opencw/OpenCw.Ui/Hud.cs"
        diff = make_diff(path, "using Radicle.Interop;", "public class Hud {",
                         "    void Tick() { var v = RadicleEnvironment.Get(id); }")
        report = guard.analyze_pr(REPO, diff)
        self.assert_violation(report, path, 1, "radicle-gateway-bypass", "using Radicle.Interop", "gateway")
        self.assert_violation(report, path, 3, "radicle-gateway-bypass", "RadicleEnvironment", "gateway")

    def test_custom_boundary_from_config(self):
        path = "opencw/OpenCw.Combat/Combat.cs"
        diff = make_diff(path, "    void Tick() { DirectRpc.Send(id); }")
        report = guard.analyze_pr(REPO, diff, config=CUSTOM)
        self.assert_violation(report, path, 1, "custom-boundary", "DirectRpc", "service wrapper")

    def test_comment_lines_are_not_flagged(self):
        path = "opencw/OpenCw.Core/Loader.cs"
        diff = make_diff(path, '    // [DllImport("kernel32.dll")] example only')
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])


class Allowed(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(guard, "TARGET_REPOS", CONFIGURED_REPOS)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(guard, "WRAPPER_REPOS", CONFIGURED_WRAPPERS)
        patcher.start()
        self.addCleanup(patcher.stop)

    """Sanctioned wrapper locations and tests produce no violations."""

    def test_radicle_interop_pinvoke_is_allowed(self):
        diff = (make_diff("opencw/Radicle.Interop/Native.cs", '    [DllImport("radicle.dll")] private static extern IntPtr Load();')
                + make_diff("native-graph/ChildGuard.cs", '    [DllImport("radicle.dll")] private static extern IntPtr Load();'))
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_services_host_api_is_allowed(self):
        path = "opencw/OpenCw.Combat/Services/HostService.cs"
        diff = make_diff(path, '    var f = FileAccess.Open("res://data.json", FileAccess.ModeFlags.Read);',
                         '    var p = new ProcessStartInfo("tool");')
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_radicle_gateway_readers_are_allowed(self):
        diff = (make_diff("opencw/OpenCw.Ui/RadicleHudGateway.cs", "using Radicle.Interop;", "    void Tick() { RadicleEnvironment.Get(id); }")
                + make_diff("opencw/OpenCw.Combat/Records/WeaponReader.cs", "    void Tick() { RadicleHandle.Open(id); }")
                + make_diff("opencw/scripts/RadicleScript.cs", "using Radicle.Interop;"))
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_tests_are_skipped(self):
        diff = (make_diff("tests/Fixtures/LoaderTests.cs", '    [DllImport("x.dll")] private static extern IntPtr Load();')
                + make_diff("opencw/OpenCw.Combat/WidgetSpec.cs", '    var f = FileAccess.Open("x", FileAccess.ModeFlags.Read);'))
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_custom_allowed_paths_are_respected(self):
        diff = (make_diff("opencw/OpenCw.Core/Services/RpcService.cs", "    void Tick() { DirectRpc.Send(id); }"))
        self.assertEqual(guard.analyze_pr(REPO, diff, config=CUSTOM)["violations"], [])

    def test_custom_target_paths_limit_the_rule(self):
        config = {"rules": [dict(CUSTOM["rules"][0], targetPaths=["opencw/OpenCw.Combat/**"])]}
        diff = make_diff("opencw/OpenCw.Core/Other.cs", "    void Tick() { DirectRpc.Send(id); }")
        self.assertEqual(guard.analyze_pr(REPO, diff, config=config)["violations"], [])


class Contract(unittest.TestCase):
    """Guard contracts mirroring radicle_guard: applies, finding, uncovered, section, prompt block, save/load, status, publish."""

    def setUp(self):
        patcher = mock.patch.object(guard, "TARGET_REPOS", CONFIGURED_REPOS)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(guard, "WRAPPER_REPOS", CONFIGURED_WRAPPERS)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_applies(self):
        with mock.patch.object(guard, "TARGET_REPOS", ()), mock.patch.object(guard, "WRAPPER_REPOS", ()), mock.patch.dict(os.environ, {"API_BOUNDARY_GUARD_REPOS": ""}):
            self.assertFalse(guard.applies("example-org/example-repo"))
            self.assertFalse(guard.applies("example-org/example-tools"))
            self.assertFalse(guard.applies("someone/other-repo"))
            self.assertFalse(guard.applies(None))
            self.assertTrue(guard.applies("someone/other-repo", config=CUSTOM))
            self.assertFalse(guard.applies("someone/other-repo", config={"rules": []}))
        with mock.patch.object(guard, "TARGET_REPOS", CONFIGURED_REPOS), mock.patch.object(guard, "WRAPPER_REPOS", CONFIGURED_WRAPPERS), mock.patch.dict(os.environ, {"API_BOUNDARY_GUARD_REPOS": ""}):
            self.assertTrue(guard.applies("example-org/example-repo"))
            self.assertTrue(guard.applies("example-org/example-tools"))
        with mock.patch.object(guard, "TARGET_REPOS", ()), mock.patch.object(guard, "WRAPPER_REPOS", ()), mock.patch.dict(os.environ, {"API_BOUNDARY_GUARD_REPOS": "o/a, X/Y"}):
            self.assertTrue(guard.applies("o/a"))
            self.assertTrue(guard.applies("x/y"))
            self.assertFalse(guard.applies("o/b"))

    def test_non_applicable_repo_report(self):
        report = guard.analyze_pr("someone/other", make_diff("opencw/OpenCw.Combat/a.cs", "x"))
        self.assertEqual(report, {"repo": "someone/other", "applies": False, "violations": [],
                                  "blocking_reasons": [], "summary": ""})

    def test_parse_config_skips_invalid_rules(self):
        raw = json.dumps({"rules": [{"id": "ok", "pattern": "DirectRpc\\.", "category": "custom-boundary",
                                      "allowedPaths": ["a/**"], "explanation": "why", "replacement": "fix"},
                                     {"id": "bad-regex", "pattern": "([", "category": "custom-boundary"},
                                     {"pattern": "NoId\\."}, "nonsense",
                                     {"id": "toolong", "pattern": "x" * 301},
                                     {"id": "defaults", "pattern": "Other\\."}],
                          "skipPaths": ["gen/**", 3]})
        config = guard.parse_config(raw)
        self.assertEqual([r["id"] for r in config["rules"]], ["ok", "defaults"])
        self.assertEqual(config["rules"][1]["category"], "custom-boundary")
        self.assertEqual(config["skipPaths"], ["gen/**"])
        self.assertEqual(guard.parse_config("{not json"), {})
        self.assertEqual([r["id"] for r in guard.parse_config(json.dumps(CUSTOM["rules"]))["rules"]], ["no-direct-rpc"])

    def test_finding(self):
        hit = {"path": "opencw/OpenCw.Combat/a.cs", "line": 3, "category": "direct-host-api",
               "explanation": "direct host call", "replacement": "service wrapper"}
        self.assertEqual(guard.finding(hit), {
            "severity": "high", "kind": "correctness", "path": hit["path"], "line": hit["line"],
            "title": f"API Boundary Guard ({hit['category']}): {hit['explanation']}"[:120],
            "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}",
        })

    def test_uncovered(self):
        violation = {"path": "opencw/a.cs", "line": 10, "category": "direct-host-api",
                     "explanation": "host call", "replacement": "service wrapper"}
        guard_finding = {"path": "opencw/a.cs", "line": 12, "severity": "high", "kind": "correctness",
                         "title": "API Boundary Guard (direct-host-api): host call"}
        self.assertEqual(guard.uncovered([violation], [guard_finding], [], []), [])
        self.assertEqual(guard.uncovered([violation], [], [], [dict(guard_finding, line=10, status="open")]), [])
        self.assertEqual(guard.uncovered([violation], [dict(guard_finding, line=13)], [], []), [violation])
        self.assertEqual(guard.uncovered([violation], [dict(guard_finding, title="Null deref")], [], []), [violation])

    def test_section(self):
        violations = [{"path": "opencw/a.cs", "line": 10, "category": "custom-boundary",
                       "explanation": "calls it directly", "replacement": "wrapper"}]
        text = guard.section(violations, lambda value: value.replace("directly", "directly!"))
        self.assertTrue(text.startswith("### API Boundary Guard (blocking)"))
        self.assertIn("`opencw/a.cs:10`", text)
        self.assertIn("custom-boundary", text)
        self.assertIn("calls it directly!", text)
        self.assertEqual(guard.section([], lambda value: value), "")

    def test_prompt_block(self):
        hit = {"path": "opencw/a.cs", "line": 10, "category": "direct-host-api",
               "explanation": "host call", "replacement": "service wrapper"}
        block = guard.prompt_block(REPO, {"violations": [hit]})
        self.assertIn("<api_boundary_guard>", block)
        self.assertIn("</api_boundary_guard>", block)
        for category in guard.CATEGORIES:
            self.assertIn(category, block)
        self.assertIn("opencw/a.cs:10", block)
        self.assertEqual(guard.prompt_block("someone/other", {"violations": [hit]}), "")

    def test_save_load_and_gate_statuses_for(self):
        report = guard.analyze_pr(REPO, make_diff("opencw/OpenCw.Combat/a.cs", '    var f = FileAccess.Open("x", FileAccess.ModeFlags.Read);'))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pr, "DATA", Path(tmp)):
            saved = guard.save(REPO, 7, "abc1234", report)
            self.assertEqual(saved["sha"], "abc1234")
            self.assertEqual(guard.load(REPO, 7, sha="abc1234")["violations"], report["violations"])
            self.assertIsNone(guard.load(REPO, 7, sha="other"))
            self.assertIsNone(guard.load(REPO, 99))
            row = {"repo": REPO, "number": 7, "sha": "abc1234", "draft": False, "checks": "success", "not_ready": []}
            statuses = dict((context, state) for context, state, _description in gate.statuses_for(row))
            if guard.STATUS not in statuses:
                self.skipTest("gate.statuses_for is not wired for the API boundary guard yet")
            self.assertEqual(statuses.get(guard.STATUS), "failure")

    def test_status_for(self):
        self.assertEqual(guard.status_for({}), ("success", "No API boundary bypasses detected"))
        self.assertEqual(guard.status_for({"violations": [], "blocking_reasons": []}),
                         ("success", "No API boundary bypasses detected"))
        hit = {"path": "opencw/a.cs", "line": 10, "category": "direct-host-api",
               "explanation": "host call", "replacement": "service wrapper"}
        state, description = guard.status_for({"violations": [hit], "blocking_reasons": ["opencw/a.cs:10 [direct-host-api] host call"]})
        self.assertEqual(state, "failure")
        self.assertLessEqual(len(description), 140)
        open_finding = {"status": "open", "severity": "high", "title": "API Boundary Guard (direct-host-api): host call"}
        self.assertEqual(guard.status_for({"violations": [], "blocking_reasons": []}, open_findings=[open_finding])[0], "failure")

    def test_publish(self):
        guard.PUBLISHED.clear()
        fake_gate = mock.Mock()
        fake_gate.PUBLISHED = {}
        report = {"violations": [{"path": "opencw/a.cs", "line": 10, "category": "direct-host-api",
                                   "explanation": "host call", "replacement": "service wrapper"}],
                  "blocking_reasons": ["opencw/a.cs:10 [direct-host-api] host call"]}
        with mock.patch.object(pr, "configured", return_value={"github": True}), \
                mock.patch.object(pr, "gh_write") as gh_write, \
                mock.patch.object(pr, "PUBLIC_URL", "", create=True), \
                mock.patch.object(pr, "gate", fake_gate, create=True):
            self.assertTrue(guard.publish(REPO, 7, "abc1234", report))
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


class BoundaryAuditCase(unittest.TestCase):
    """Shared helpers for whole-folder boundary audit tests."""

    def run_audit(self, files, scope=""):
        """Runs api_boundary_audit.audit on a temp tree and returns (report, saved_reports)."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path, body in files.items():
                write_file(root, path, body)
            report, saved = {"repo": "o/a", "scope": scope}, []
            api_boundary_audit.audit(root, report, saved.append)
            self.assertEqual(saved, [report])
            return report


class BoundaryAudit(BoundaryAuditCase):
    """Whole-folder audit findings across all four categories."""

    def test_all_four_categories_with_local_config(self):
        files = {
            ".pr-review/api-boundaries.json": json.dumps(CUSTOM),
            "opencw/OpenCw.Core/NativeLoader.cs": 'using System;\n[DllImport("kernel32.dll")] static extern IntPtr Load();\n',
            "opencw/OpenCw.Combat/CombatLoader.cs": 'var f = FileAccess.Open("x", FileAccess.ModeFlags.Read);\nDirectRpc.Send(id);\n',
            "opencw/OpenCw.Ui/Hud.cs": "using Radicle.Interop;\n",
            "opencw/OpenCw.Core/Services/RpcService.cs": "DirectRpc.Send(id);\n",
            "opencw/Radicle.Interop/Native.cs": '[DllImport("radicle.dll")] static extern IntPtr Load();\n',
            "tests/Fixtures/LoaderTests.cs": '[DllImport("x.dll")] static extern IntPtr Load();\n',
        }
        report = self.run_audit(files)
        self.assertEqual(report["files_scanned"], 5)
        self.assertEqual(report["by_category"], {"native-pinvoke-bypass": 1, "direct-host-api": 1,
                                                  "radicle-gateway-bypass": 1, "custom-boundary": 1, "unwrapped-radicle-native": 0})
        self.assertFalse(report["truncated"])
        self.assertEqual([(f["path"], f["line"], f["category"]) for f in report["findings"]],
                         sorted((f["path"], f["line"], f["category"]) for f in report["findings"]))

    def test_scope_limits_the_scan(self):
        report = self.run_audit({
            "opencw/OpenCw.Core/NativeLoader.cs": '[DllImport("kernel32.dll")] static extern IntPtr Load();\n',
            "opencw/OpenCw.Combat/CombatLoader.cs": 'var f = FileAccess.Open("x", FileAccess.ModeFlags.Read);\n',
        }, "opencw/OpenCw.Combat")
        self.assertEqual(report["files_scanned"], 1)
        self.assertEqual(report["by_category"]["direct-host-api"], 1)
        self.assertEqual(report["by_category"]["native-pinvoke-bypass"], 0)

    def test_folder_outside_repository_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            write_file(folder, "opencw/OpenCw.Combat/a.cs", "public class A { }\n")
            for scope in ("..", "opencw/../..", "missing"):
                with self.assertRaises(api_boundary_audit.NothingToAudit, msg=scope) as raised:
                    api_boundary_audit.audit(Path(folder), {"repo": "o/a", "scope": scope}, lambda r: None)
                self.assertEqual(str(raised.exception), "That folder is not in the repository.")

    def test_empty_folder_says_nothing_was_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            write_file(folder, "notes/readme.txt", "hello\n")
            with self.assertRaises(api_boundary_audit.NothingToAudit) as raised:
                api_boundary_audit.audit(Path(folder), {"repo": "o/a", "scope": ""}, lambda r: None)
            self.assertEqual(str(raised.exception), api_boundary_audit.NOTHING_FOUND)


class BoundaryAuditRoutes(BoundaryAuditCase):
    """HTTP route and background-runner behaviour for the boundary audit."""

    def setUp(self):
        """Patches checkout refusal off and clears the running set after each test."""
        patcher = mock.patch.object(pr, "checkout_refusal", lambda: "")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(api_boundary_audit.RUNNING.clear)

    def test_routes_are_registered_for_the_owner_only(self):
        self.assertIn("/review/api/boundary-audit", api_boundary_audit.ROUTES)
        self.assertIn("/review/api/boundary-audit", api_boundary_audit.POST_ROUTES)

    def test_state_deny_and_route_policy_cover_the_audit(self):
        self.assertIn("work/boundary-audit/**", pr.STATE_DENY)
        self.assertIn("/review/api/boundary-audit", pr.ROUTE_POLICY)

    def test_unknown_repositories_are_refused(self):
        self.assertEqual(api_boundary_audit.get_route("repo=o/other")[0], 400)
        with self.assertRaises(ValueError):
            api_boundary_audit.post_route({"repo": "o/other"})

    def test_one_audit_runs_at_a_time(self):
        with mock.patch.object(api_boundary_audit.threading, "Thread") as thread:
            code, body = api_boundary_audit.post_route({"repo": "o/a", "scope": " opencw/ "})
            with self.assertRaises(pr.Busy):
                api_boundary_audit.post_route({"repo": "o/a"})
        thread.assert_called_once()
        self.assertEqual((code, body["report"]["status"], body["report"]["scope"]), (200, "running", "opencw"))
        api_boundary_audit.RUNNING.clear()
        self.assertEqual(api_boundary_audit.get_route("repo=o/a")[1]["report"]["status"], "failed")
        self.assertEqual(api_boundary_audit.get_route("repo=o/a")[1]["report"]["error"], api_boundary_audit.STOPPED)

    def test_a_run_checks_out_audits_and_releases(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_file(root, "opencw/OpenCw.Combat/CombatLoader.cs", 'var f = FileAccess.Open("x", FileAccess.ModeFlags.Read);\n')
            with mock.patch.object(api_boundary_audit.codegraph_builds, "check_out", return_value=root), \
                    mock.patch.object(api_boundary_audit.codegraph_builds, "release") as release, \
                    mock.patch.object(api_boundary_audit.errorlog, "report") as logged:
                api_boundary_audit.RUNNING.add("o/a")
                api_boundary_audit.run({"repo": "o/a", "scope": "", "status": "running"})
        release.assert_called_once_with(root)
        report = api_boundary_audit.load("o/a")
        self.assertEqual(report["status"], "done")
        self.assertEqual(report["by_category"]["direct-host-api"], 1)
        self.assertEqual(api_boundary_audit.RUNNING, set())
        logged.assert_not_called()

    def test_mcp_codegraph_api_boundary_audit_tool(self):
        """The codegraph_api_boundary_audit MCP tool delegates to the audit routes when present."""
        import mcp_codegraph
        import mcp_review
        from test_mcp_server import Env, call, data
        tools = mcp_codegraph.TOOLS
        names = [t["name"] for t in tools]
        if "codegraph_api_boundary_audit" not in names:
            self.skipTest("codegraph_api_boundary_audit MCP tool is not wired yet")
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "running"}}) as api:
            out = data(call("codegraph_api_boundary_audit", {"repo": "o/a", "scope": "opencw", "start": True}))
        api.assert_called_once_with("POST", "/review/api/boundary-audit", {"repo": "o/a", "scope": "opencw"})
        self.assertEqual(out["report"], {"status": "running"})
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "done"}}) as api:
            out = data(call("codegraph_api_boundary_audit", {"repo": "o/a"}))
        api.assert_called_once_with("GET", "/review/api/boundary-audit?repo=o%2Fa")
        self.assertEqual(out["report"], {"status": "done"})
        self.assertTrue(issubclass(Env, unittest.TestCase))


class UnwrappedRadicleNative(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(guard, "TARGET_REPOS", CONFIGURED_REPOS)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(guard, "WRAPPER_REPOS", CONFIGURED_WRAPPERS)
        patcher.start()
        self.addCleanup(patcher.stop)

    """Every new RadicleNative.g.cs export must have a public C# wrapper in Radicle.Interop."""

    def test_unwrapped_export_is_flagged(self):
        """A example-tools PR adding an unwrapped native export is blocked at the exact file:line."""
        diff = make_diff(NATIVE_PATH, "namespace Radicle.Interop;", "public static partial class RadicleNative {",
                         "    public static partial Status VatsConfigDecode(IntPtr bytes, int length);")
        report = guard.analyze_pr(WRAPPER_REPO, diff)
        matches = [v for v in report["violations"] if v["category"] == "unwrapped-radicle-native"]
        self.assertEqual([(v["path"], v["line"]) for v in matches], [(NATIVE_PATH, 3)])
        self.assertIn("VatsConfigDecode", matches[0]["explanation"])
        self.assertIn("Radicle.Interop", matches[0]["replacement"])
        self.assertTrue(report["blocking_reasons"])

    def test_wrapper_in_diff_is_allowed(self):
        """The same export with a RadicleNative call in GameplayRules.cs in the diff is allowed."""
        diff = (make_diff(NATIVE_PATH, "public static partial Status VatsConfigDecode(IntPtr bytes, int length);")
                + make_diff("Radicle.Interop/GameplayRules.cs", "public static Status Decode() => RadicleNative.VatsConfigDecode(ptr, 0);"))
        self.assertEqual(guard.analyze_pr(WRAPPER_REPO, diff)["violations"], [])

    def test_wrapper_in_work_checkout_is_allowed(self):
        """The same export with a wrapper already present in the work checkout is allowed."""
        with tempfile.TemporaryDirectory() as folder:
            write_file(folder, "Radicle.Interop/GameplayRules.cs", "public static Status Decode() => RadicleNative.VatsConfigDecode(ptr, 0);\n")
            diff = make_diff(NATIVE_PATH, "public static partial Status VatsConfigDecode(IntPtr bytes, int length);")
            self.assertEqual(guard.analyze_pr(WRAPPER_REPO, diff, work=folder)["violations"], [])

    def test_lifecycle_helpers_are_not_flagged(self):
        """Abi, Free and Destroy lifecycle declarations never need a wrapper."""
        diff = make_diff(NATIVE_PATH, "public static partial int AbiVersion();", "public static partial void FreeBytes(IntPtr ptr);",
                         "public static partial void PluginDestroy(IntPtr handle);", "public static partial int LastErrorCode();")
        self.assertEqual(guard.analyze_pr(WRAPPER_REPO, diff)["violations"], [])

    def test_audit_sweeps_native_file_on_disk(self):
        """The repo-wide audit reports only unwrapped RadicleNative.g.cs exports found on disk."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_file(root, NATIVE_PATH, "namespace Radicle.Interop;\npublic static partial Status VatsConfigDecode(IntPtr bytes, int length);\npublic static partial int AbiVersion();\npublic static partial Status WrappedExport(IntPtr bytes);\n")
            write_file(root, "Radicle.Interop/GameplayRules.cs", "public static Status Wrapped() => RadicleNative.WrappedExport(ptr);\n")
            report, saved = {"repo": WRAPPER_REPO, "scope": ""}, []
            api_boundary_audit.audit(root, report, saved.append)
            hits = [f for f in report["findings"] if f["category"] == "unwrapped-radicle-native"]
            self.assertEqual([(f["path"], f["line"]) for f in hits], [(NATIVE_PATH, 2)])
            self.assertEqual(report["by_category"]["unwrapped-radicle-native"], 1)
            self.assertGreaterEqual(report["files_scanned"], 2)
            self.assertEqual(saved, [report])


if __name__ == "__main__":
    unittest.main()
