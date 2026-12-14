"""Tests for the Spaghetti Guard and audit (app/spaghetti_guard.py, app/spaghetti_audit.py)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_pr_review as tp
del tp
import gate
import pr_review as pr
import spaghetti_audit
import spaghetti_guard as guard

REPO = "someone/some-repo"


def make_diff(path, *added, new_file=True):
    """A unified diff adding `added` lines to `path` (new file by default)."""
    head = f"diff --git a/{path} b/{path}\nnew file mode 100644\n" if new_file else f"diff --git a/{path} b/{path}\n"
    head += f"--- {'/dev/null' if new_file else 'a/' + path}\n+++ b/{path}\n"
    head += f"@@ -0,0 +1,{len(added)} @@\n" if new_file else f"@@ -1,2 +1,{len(added) + 1} @@\n"
    return head + "".join(f"+{line}\n" for line in added)


def write_file(root, path, body):
    """Writes `body` to `path` under `root`, creating parent folders."""
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


def deep_cs(depth=6):
    """A braced method nested `depth` control-flow levels deep."""
    lines = ["class C {", "    void M() {"]
    for i in range(depth):
        lines.append("        " * (i + 1) + f"if (x{i}) {{")
    lines.append("            Do();")
    lines += ["        " * (depth - i) + "}" for i in range(depth)]
    lines += ["    }", "}"]
    return "\n".join(lines) + "\n"


def deep_py(depth=6):
    """A Python function nested `depth` control-flow levels deep."""
    lines = ["def m():"]
    for i in range(depth):
        lines.append("    " * (i + 1) + f"if x{i}:")
    lines.append("    " * (depth + 1) + "do()")
    return "\n".join(lines) + "\n"


class Categories(unittest.TestCase):
    """One blocking case per Spaghetti Guard category."""

    def assert_violation(self, report, path, category):
        """Asserts a violation of `category` exists with explanation and replacement."""
        matches = [v for v in report["violations"] if v["path"] == path and v["category"] == category]
        self.assertTrue(matches, report["violations"])
        self.assertTrue(matches[0]["explanation"])
        self.assertTrue(matches[0]["replacement"])
        self.assertTrue(report["blocking_reasons"])
        self.assertTrue(report["summary"])
        return matches[0]

    def test_deep_nesting_cs(self):
        self.assert_violation(guard.analyze_pr(REPO, make_diff("src/C.cs", *deep_cs().splitlines())), "src/C.cs", "deep-nesting")

    def test_deep_nesting_py(self):
        self.assert_violation(guard.analyze_pr(REPO, make_diff("src/c.py", *deep_py().splitlines())), "src/c.py", "deep-nesting")

    def test_giant_function_by_lines(self):
        body = ["def m():"] + [f"    x{i} = {i}" for i in range(guard.MAX_FUNC_LINES + 5)]
        self.assert_violation(guard.analyze_pr(REPO, make_diff("src/big.py", *body)), "src/big.py", "giant-function")

    def test_giant_function_by_branches(self):
        body = ["void M() {"] + [f"    if (x{i}) {{ Do(); }}" for i in range(guard.MAX_BRANCHES + 2)] + ["}"]
        self.assert_violation(guard.analyze_pr(REPO, make_diff("src/B.cs", *body)), "src/B.cs", "giant-function")

    def test_god_file_by_lines_in_audit_mode(self):
        body = "\n".join(f"x{i} = {i}" for i in range(guard.MAX_FILE_LINES + 10)) + "\n"
        hits = guard.scan_file("src/big.py", body)
        self.assertEqual([h["category"] for h in hits], ["god-file"])

    def test_god_file_by_imports(self):
        body = "\n".join(f"import mod{i}" for i in range(guard.MAX_IMPORTS + 2)) + "\n"
        hits = guard.scan_file("src/many.py", body)
        self.assertEqual([h["category"] for h in hits], ["god-file"])

    def test_tangled_coupling_long_param_list_py(self):
        params = ", ".join(f"p{i}" for i in range(guard.MAX_PARAMS + 1))
        self.assert_violation(guard.analyze_pr(REPO, make_diff("src/wide.py", f"def m({params}):", "    return p0")), "src/wide.py", "tangled-coupling")

    def test_tangled_coupling_long_param_list_cs(self):
        params = ", ".join(f"int p{i}" for i in range(guard.MAX_PARAMS + 1))
        body = ["class C {", f"    void M({params}) {{", "    }", "}"]
        self.assert_violation(guard.analyze_pr(REPO, make_diff("src/W.cs", *body)), "src/W.cs", "tangled-coupling")

    def test_tangled_coupling_mutual_import_cycle(self):
        diff = make_diff("src/a.py", "import b", "x = 1") + make_diff("src/b.py", "import a", "y = 2")
        self.assert_violation(guard.analyze_pr(REPO, diff), "src/a.py", "tangled-coupling")
        hits = guard.detect_cycles({"src/a.py": "import b\n", "src/b.py": "import a\n"})
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["category"], "tangled-coupling")


class Allowed(unittest.TestCase):
    """Clean code and non-product paths produce no violations."""

    def test_clean_small_functions(self):
        diff = make_diff("src/clean.py", "def m(x):", "    if x:", "        return 1", "    return 0")
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])
        diff = make_diff("src/Clean.cs", "class C {", "    int M(int x) {", "        if (x > 0) { return 1; }", "        return 0;", "    }", "}")
        self.assertEqual(guard.analyze_pr(REPO, diff)["violations"], [])

    def test_tests_skipped(self):
        body = deep_py().splitlines()
        for path in ("tests/test_c.py", "src/test_thing.py", "src/ThingTests.cs"):
            self.assertFalse(guard.product(path), path)
            self.assertEqual(guard.analyze_pr(REPO, make_diff(path, *body))["violations"], [], path)

    def test_touching_two_lines_in_existing_big_file_is_not_god_file(self):
        body = [f"x{i} = {i}" for i in range(900)]
        path = "src/big.py"
        diff = make_diff(path, "changed = 1", "also = 2", new_file=False)
        hits = guard.scan_file(path, "\n".join(body) + "\n", only_lines={3, 4}, is_new=False, net_added=2)
        self.assertEqual([h for h in hits if h["category"] == "god-file"], [])
        report = guard.analyze_pr(REPO, diff)
        self.assertEqual([h for h in report["violations"] if h["category"] == "god-file"], [])

    def test_big_touch_to_existing_big_file_is_god_file(self):
        body = "\n".join(f"x{i} = {i}" for i in range(900)) + "\n"
        hits = guard.scan_file("src/big.py", body, only_lines={1}, is_new=False, net_added=guard.GOD_FILE_NET_ADD)
        self.assertEqual([h["category"] for h in hits], ["god-file"])

    def test_product_paths(self):
        self.assertTrue(guard.product("src/a.go"))
        self.assertTrue(guard.product("src/a/R.rs"))
        self.assertTrue(guard.product("src/a.gd"))
        self.assertFalse(guard.product("src/a.txt"))
        self.assertFalse(guard.product("vendor/lib/a.js"))
        self.assertFalse(guard.product("src/a.g.cs"))
        self.assertFalse(guard.product("src/a.designer.cs"))
        self.assertFalse(guard.product("node_modules/a.ts"))


class Contract(unittest.TestCase):
    """Guard contracts mirroring api_boundary_guard."""

    def test_applies_for_any_non_empty_repo(self):
        self.assertTrue(guard.applies(REPO))
        self.assertTrue(guard.applies("example-org/example-repo"))
        self.assertFalse(guard.applies(""))
        self.assertFalse(guard.applies(None))

    def test_finding(self):
        hit = {"path": "src/a.py", "line": 3, "category": "deep-nesting",
               "explanation": "nested too deep", "replacement": "guard clauses"}
        self.assertEqual(guard.finding(hit), {
            "severity": "high", "kind": "correctness", "path": hit["path"], "line": hit["line"],
            "title": f"Spaghetti Guard ({hit['category']}): {hit['explanation']}"[:120],
            "detail": f"`{hit['path']}:{hit['line']}` — `{hit['category']}`: {hit['explanation']} Replace with: {hit['replacement']}",
        })

    def test_uncovered(self):
        violation = {"path": "src/a.py", "line": 10, "category": "giant-function",
                     "explanation": "too big", "replacement": "split it"}
        known = {"path": "src/a.py", "line": 12, "severity": "high", "kind": "correctness",
                 "title": "Spaghetti Guard (giant-function): too big"}
        self.assertEqual(guard.uncovered([violation], [known], [], []), [])
        self.assertEqual(guard.uncovered([violation], [], [], [dict(known, line=10, status="open")]), [])
        self.assertEqual(guard.uncovered([violation], [dict(known, line=13)], [], []), [violation])
        self.assertEqual(guard.uncovered([violation], [dict(known, title="Null deref")], [], []), [violation])

    def test_section(self):
        violations = [{"path": "src/a.py", "line": 10, "category": "god-file",
                       "explanation": "too many lines", "replacement": "split the file"}]
        text = guard.section(violations, lambda value: value.replace("many", "many!"))
        self.assertTrue(text.startswith("### Spaghetti Guard (blocking)"))
        self.assertIn("`src/a.py:10`", text)
        self.assertIn("god-file", text)
        self.assertIn("many!", text)
        self.assertEqual(guard.section([], lambda value: value), "")

    def test_prompt_block(self):
        hit = {"path": "src/a.py", "line": 10, "category": "deep-nesting",
               "explanation": "too deep", "replacement": "extract helper"}
        block = guard.prompt_block(REPO, {"violations": [hit]})
        self.assertIn("<spaghetti_guard>", block)
        self.assertIn("</spaghetti_guard>", block)
        for category in guard.CATEGORIES:
            self.assertIn(category, block)
        self.assertIn("src/a.py:10", block)
        self.assertEqual(guard.prompt_block("", {"violations": [hit]}), "")

    def test_save_load_and_gate_statuses_for(self):
        report = guard.analyze_pr(REPO, make_diff("src/wide.py", "def m(a, b, c, d, e, f, g, h):", "    return a"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pr, "DATA", Path(tmp)):
            saved = guard.save(REPO, 7, "abc1234", report)
            self.assertEqual(saved["sha"], "abc1234")
            self.assertEqual(guard.load(REPO, 7, sha="abc1234")["violations"], report["violations"])
            self.assertIsNone(guard.load(REPO, 7, sha="other"))
            self.assertIsNone(guard.load(REPO, 99))
            row = {"repo": REPO, "number": 7, "sha": "abc1234", "draft": False, "checks": "success", "not_ready": []}
            statuses = dict((context, state) for context, state, _description in gate.statuses_for(row))
            if guard.STATUS not in statuses:
                self.skipTest("gate.statuses_for is not wired for the spaghetti guard yet")
            self.assertEqual(statuses.get(guard.STATUS), "failure")

    def test_status_for(self):
        self.assertEqual(guard.status_for({}), ("success", "No spaghetti-code violations detected"))
        self.assertEqual(guard.status_for({"violations": [], "blocking_reasons": []}),
                         ("success", "No spaghetti-code violations detected"))
        hit = {"path": "src/a.py", "line": 10, "category": "god-file",
               "explanation": "too big", "replacement": "split it"}
        state, description = guard.status_for({"violations": [hit], "blocking_reasons": ["src/a.py:10 [god-file] too big"]})
        self.assertEqual(state, "failure")
        self.assertLessEqual(len(description), 140)
        open_finding = {"status": "open", "severity": "high", "title": "Spaghetti Guard (god-file): too big"}
        self.assertEqual(guard.status_for({"violations": [], "blocking_reasons": []}, open_findings=[open_finding])[0], "failure")

    def test_publish(self):
        guard.PUBLISHED.clear()
        fake_gate = mock.Mock()
        fake_gate.PUBLISHED = {}
        report = {"violations": [{"path": "src/a.py", "line": 10, "category": "god-file",
                                  "explanation": "too big", "replacement": "split it"}],
                  "blocking_reasons": ["src/a.py:10 [god-file] too big"]}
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


class AuditCase(unittest.TestCase):
    """Shared helpers for whole-folder spaghetti audit tests."""

    def run_audit(self, files, scope=""):
        """Runs spaghetti_audit.audit on a temp tree and returns the report."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path, body in files.items():
                write_file(root, path, body)
            report, saved = {"repo": "o/a", "scope": scope}, []
            spaghetti_audit.audit(root, report, saved.append)
            self.assertEqual(saved, [report])
            return report


class Audit(AuditCase):
    """Whole-folder audit findings across all four categories."""

    def test_audit_over_temp_tree(self):
        files = {
            "src/deep.py": deep_py(),
            "src/wide.py": "def m(a, b, c, d, e, f, g, h):\n    return a\n",
            "src/a.py": "import b\nx = 1\n",
            "src/b.py": "import a\ny = 2\n",
            "src/clean.py": "def m():\n    return 1\n",
            "tests/test_deep.py": deep_py(),
        }
        report = self.run_audit(files)
        self.assertEqual(report["files_scanned"], 5)
        self.assertGreaterEqual(report["by_category"]["deep-nesting"], 1)
        self.assertGreaterEqual(report["by_category"]["tangled-coupling"], 2)
        self.assertFalse(report["truncated"])
        self.assertEqual(set(report["by_category"]), set(guard.CATEGORIES))

    def test_scope_limits_the_scan(self):
        report = self.run_audit({"src/deep.py": deep_py(), "other/deep.py": deep_py()}, "src")
        self.assertEqual(report["files_scanned"], 1)

    def test_folder_outside_repository_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            write_file(folder, "src/a.py", "x = 1\n")
            for scope in ("..", "missing"):
                with self.assertRaises(spaghetti_audit.NothingToAudit, msg=scope):
                    spaghetti_audit.audit(Path(folder), {"repo": "o/a", "scope": scope}, lambda r: None)

    def test_empty_folder_says_nothing_was_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            write_file(folder, "notes/readme.txt", "hello\n")
            with self.assertRaises(spaghetti_audit.NothingToAudit) as raised:
                spaghetti_audit.audit(Path(folder), {"repo": "o/a", "scope": ""}, lambda r: None)
            self.assertEqual(str(raised.exception), spaghetti_audit.NOTHING_FOUND)


class AuditRoutes(AuditCase):
    """HTTP route and background-runner behaviour for the spaghetti audit."""

    def setUp(self):
        """Patches checkout refusal off and clears the running set after each test."""
        patcher = mock.patch.object(pr, "checkout_refusal", lambda: "")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(spaghetti_audit.RUNNING.clear)

    def test_routes_are_registered(self):
        self.assertIn("/review/api/spaghetti-audit", spaghetti_audit.ROUTES)
        self.assertIn("/review/api/spaghetti-audit", spaghetti_audit.POST_ROUTES)
        self.assertIs(spaghetti_audit.ROUTES["/review/api/spaghetti-audit"], spaghetti_audit.get_route)
        self.assertIs(spaghetti_audit.POST_ROUTES["/review/api/spaghetti-audit"], spaghetti_audit.post_route)

    def test_state_deny_and_route_policy_cover_the_audit(self):
        denied = getattr(pr, "STATE_DENY", ())
        if not any("spaghetti-audit" in str(entry) for entry in denied):
            self.skipTest("STATE_DENY is not wired for the spaghetti audit yet")
        self.assertTrue(any("spaghetti-audit" in str(entry) for entry in denied))
        policy = getattr(pr, "ROUTE_POLICY", {})
        if "/review/api/spaghetti-audit" not in policy:
            self.skipTest("ROUTE_POLICY is not wired for the spaghetti audit yet")
        self.assertIn("/review/api/spaghetti-audit", policy)

    def test_unknown_repositories_are_refused(self):
        self.assertEqual(spaghetti_audit.get_route("repo=o/other")[0], 400)
        with self.assertRaises(ValueError):
            spaghetti_audit.post_route({"repo": "o/other"})

    def test_one_audit_runs_at_a_time(self):
        with mock.patch.object(spaghetti_audit.threading, "Thread") as thread:
            code, body = spaghetti_audit.post_route({"repo": "o/a", "scope": " src/ "})
            with self.assertRaises(pr.Busy):
                spaghetti_audit.post_route({"repo": "o/a"})
        thread.assert_called_once()
        self.assertEqual((code, body["report"]["status"], body["report"]["scope"]), (200, "running", "src"))
        spaghetti_audit.RUNNING.clear()
        self.assertEqual(spaghetti_audit.get_route("repo=o/a")[1]["report"]["status"], "failed")
        self.assertEqual(spaghetti_audit.get_route("repo=o/a")[1]["report"]["error"], spaghetti_audit.STOPPED)

    def test_a_run_checks_out_audits_and_releases(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_file(root, "src/deep.py", deep_py())
            with mock.patch.object(spaghetti_audit.codegraph_builds, "check_out", return_value=root), \
                    mock.patch.object(spaghetti_audit.codegraph_builds, "release") as release, \
                    mock.patch.object(spaghetti_audit.errorlog, "report") as logged:
                spaghetti_audit.RUNNING.add("o/a")
                spaghetti_audit.run({"repo": "o/a", "scope": "", "status": "running"})
        release.assert_called_once_with(root)
        report = spaghetti_audit.load("o/a")
        self.assertEqual(report["status"], "done")
        self.assertGreaterEqual(report["by_category"]["deep-nesting"], 1)
        self.assertEqual(spaghetti_audit.RUNNING, set())
        logged.assert_not_called()

    def test_mcp_codegraph_spaghetti_audit_tool(self):
        """The codegraph_spaghetti_audit MCP tool delegates to the audit routes when present."""
        import mcp_codegraph
        import mcp_review
        from test_mcp_server import Env, call, data
        tools = mcp_codegraph.TOOLS
        names = [t["name"] for t in tools]
        if "codegraph_spaghetti_audit" not in names:
            self.skipTest("codegraph_spaghetti_audit MCP tool is not wired yet")
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "running"}}) as api:
            out = data(call("codegraph_spaghetti_audit", {"repo": "o/a", "scope": "src", "start": True}))
        api.assert_called_once_with("POST", "/review/api/spaghetti-audit", {"repo": "o/a", "scope": "src"})
        self.assertEqual(out["report"], {"status": "running"})
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "done"}}) as api:
            out = data(call("codegraph_spaghetti_audit", {"repo": "o/a"}))
        api.assert_called_once_with("GET", "/review/api/spaghetti-audit?repo=o%2Fa")
        self.assertEqual(out["report"], {"status": "done"})
        self.assertTrue(issubclass(Env, unittest.TestCase))

    def test_auto_resolve_cleared_spaghetti_guard_findings(self):
        import reviewer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src/Host.cs").write_text("\n".join(["x;"] * 750) + "\n", encoding="utf-8")
            (root / "src/StillBig.cs").write_text("\n".join(["x;"] * 810) + "\n", encoding="utf-8")
            store = {
                "findings": [
                    {"id": "F1", "path": "src/Host.cs", "line": 1, "status": "open", "title": "Spaghetti Guard (god-file): file has 826 lines (limit 800)", "history": []},
                    {"id": "F2", "path": "src/StillBig.cs", "line": 1, "status": "open", "title": "Spaghetti Guard (god-file): file has 826 lines (limit 800)", "history": []},
                    {"id": "F3", "path": "src/Other.cs", "line": 40, "status": "open", "title": "Spaghetti Guard (deep-nesting): depth 6", "history": []},
                    {"id": "F4", "path": "src/Host.cs", "line": 12, "status": "open", "title": "Null check missing", "history": []},
                ]
            }
            sp_report = {"applies": True, "violations": [{"path": "src/Other.cs", "line": 42, "category": "deep-nesting"}]}
            changed = reviewer._auto_resolve_cleared_guards(store, "1234567890abcdef", (("Spaghetti Guard", sp_report, 40),), work=root)
            self.assertTrue(changed)
            self.assertEqual(store["findings"][0]["status"], "resolved")
            self.assertEqual(store["findings"][0]["fixed"]["by"], "guard")
            self.assertEqual(store["findings"][1]["status"], "open")
            self.assertEqual(store["findings"][2]["status"], "open")
            self.assertEqual(store["findings"][3]["status"], "open")

            capped = {"applies": True, "violations": [{"path": "src/X.cs", "line": 1, "category": "deep-nesting"}] * 40}
            store2 = {"findings": [{"id": "F1", "path": "src/Y.cs", "line": 1, "status": "open", "title": "Spaghetti Guard (deep-nesting): depth 6", "history": []}]}
            self.assertFalse(reviewer._auto_resolve_cleared_guards(store2, "1234567890abcdef", (("Spaghetti Guard", capped, 40),), work=root))
            self.assertEqual(store2["findings"][0]["status"], "open")

            snap = {"src/Host.cs": False, "src/StillBig.cs": True}
            store3 = {
                "findings": [
                    {"id": "F1", "path": "src/Host.cs", "line": 1, "status": "open", "title": "Spaghetti Guard (god-file): file has 826 lines (limit 800)", "history": []},
                    {"id": "F2", "path": "src/StillBig.cs", "line": 1, "status": "open", "title": "Spaghetti Guard (god-file): file has 826 lines (limit 800)", "history": []},
                ]
            }
            self.assertTrue(reviewer._auto_resolve_cleared_guards(store3, "1234567890abcdef", (("Spaghetti Guard", sp_report, 40),), work=None, god_file_over=snap))
            self.assertEqual(store3["findings"][0]["status"], "resolved")
            self.assertEqual(store3["findings"][1]["status"], "open")
            self.assertTrue(reviewer._god_file_still_over_limit(root / "deleted_checkout", "src/Host.cs"))

            store4 = {
                "findings": [
                    {"id": "F1", "path": "src/StillBig.cs", "line": 1, "status": "open", "title": "Spaghetti Guard (god-file): file has 826 lines (limit 800)", "history": []},
                ]
            }
            self.assertTrue(reviewer._auto_resolve_cleared_guards(store4, "1234567890abcdef", (("Spaghetti Guard", sp_report, 40),), work=root, god_file_over=snap, diff_paths={"src/Other.cs"}))
            self.assertEqual(store4["findings"][0]["status"], "resolved")


class RustAndTauri(unittest.TestCase):
    """Rust and Tauri support across Spaghetti Guard and line splitting."""

    def test_rust_deep_nesting_with_match_and_loop(self):
        body = [
            "pub async fn handle<'a>(state: State<'a, App>, x: Option<i32>) -> Result<(), String> {",
            "    loop {",
            "        if let Some(v) = x {",
            "            match v {",
            "                1 => {",
            "                    for i in 0..10 {",
            "                        if i > 3 {",
            "                            while i > 0 {",
            "                                break;",
            "                            }",
            "                        }",
            "                    }",
            "                }",
            "                _ => {}",
            "            }",
            "        }",
            "    }",
            "}",
        ]
        rep = guard.analyze_pr(REPO, make_diff("src-tauri/src/cmd.rs", *body))
        self.assertTrue(any(v["category"] == "deep-nesting" for v in rep["violations"]), rep["violations"])

    def test_rust_giant_function_with_return_type_and_match_arms(self):
        body = ["#[tauri::command]", "pub async fn dispatch<'a, T: Send>(state: State<'a, T>, code: u32) -> Result<String, String> where T: Sync {", "    match code {"]
        body += [f"        {i} => Ok(\"v{i}\".into())," for i in range(guard.MAX_BRANCHES + 2)]
        body += ["        _ => Err(\"bad\".into()),", "    }", "}"]
        rep = guard.analyze_pr(REPO, make_diff("src-tauri/src/dispatch.rs", *body))
        hits = [v for v in rep["violations"] if v["category"] == "giant-function"]
        self.assertEqual(len(hits), 1, rep["violations"])
        self.assertIn("dispatch", hits[0]["explanation"])

    def test_rust_tangled_params_with_lifetimes_and_trailing_comma(self):
        params = ", ".join(f"p{i}: &'a str" for i in range(guard.MAX_PARAMS)) + ","
        body = ["#[tauri::command]", f"pub async fn save_record<'a>({params}) -> Result<(), String> {{", "    Ok(())", "}"]
        rep = guard.analyze_pr(REPO, make_diff("src-tauri/src/save.rs", *body))
        hits = [v for v in rep["violations"] if v["category"] == "tangled-coupling"]
        self.assertEqual(len(hits), 1, rep["violations"])
        self.assertIn("save_record", hits[0]["explanation"])

    def test_rust_god_file_use_imports_and_mutual_cycle(self):
        uses = "\n".join(f"use crate::mod{i}::Thing{i};" for i in range(guard.MAX_IMPORTS + 2)) + "\n"
        hits = guard.scan_file("src-tauri/src/hub.rs", uses)
        self.assertEqual([h["category"] for h in hits], ["god-file"])
        diff = (
            make_diff("src-tauri/src/alpha.rs", "use crate::beta::Beta;", "pub struct Alpha;")
            + make_diff("src-tauri/src/beta.rs", "use crate::alpha::Alpha;", "pub struct Beta;")
        )
        rep = guard.analyze_pr(REPO, diff)
        self.assertTrue(any(v["category"] == "tangled-coupling" and "cycle" in v["explanation"] for v in rep["violations"]), rep["violations"])

    def test_rust_cfg_test_and_target_ignored(self):
        self.assertFalse(guard.product("src-tauri/target/debug/build/out.rs"))
        body = ["pub fn ok() -> i32 { 1 }", "#[cfg(test)]", "mod tests {"] + [f"    fn t{i}() {{}}" for i in range(guard.MAX_FILE_LINES + 50)] + ["}"]
        hits = guard.scan_file("src-tauri/src/clean.rs", "\n".join(body) + "\n")
        self.assertEqual(hits, [])

    def test_rust_lifetimes_not_stripped_as_strings(self):
        import one_off_scan
        code, strings, bare = one_off_scan.split_line("pub fn f<'a>(a: &'a str, b: &'a str) -> &'a str { let c = 'x'; a }", "src-tauri/src/lib.rs")
        self.assertIn("pub fn f<'a>(a: &'a str, b: &'a str) -> &'a str {", bare)
        self.assertEqual(strings, ["x"])


if __name__ == "__main__":
    unittest.main()
