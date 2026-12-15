import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review
del test_pr_review
import feature_complete_guard as guard


def _diff(path, *added):
    return (
        f"diff --git a/{path} b/{path}\n"
        f"new file mode 100644\n"
        f"--- /dev/null\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,{len(added)} @@\n"
        + "".join(f"+{line}\n" for line in added)
    )


class FeatureCompleteGuardTests(unittest.TestCase):
    def test_flags_stubs_across_cs_rust_py_and_ts(self):
        diff = (
            _diff("opencw/OpenCw.Ui/Menu.cs", "public void Open() { throw new NotImplementedException(); }")
            + _diff("src-tauri/src/cmd.rs", "pub fn save() { todo!(); }")
            + _diff("tools/run.py", "def go(): raise NotImplementedError")
            + _diff("frontend/src/App.tsx", 'export function run() { throw new Error("Not implemented yet"); }')
        )
        rep = guard.analyze_pr("example-org/example-repo", diff)
        self.assertEqual(len(rep["violations"]), 4, rep["violations"])
        self.assertTrue(all(v["category"] == "unfinished-stub" for v in rep["violations"]))
        st, desc = guard.status_for(rep)
        self.assertEqual(st, "failure")
        self.assertIn("unfinished-stub: 4", desc)

    def test_flags_placeholder_ui_and_dead_click_handlers(self):
        diff = _diff(
            "frontend/src/Panel.tsx",
            'export const Panel = () => <button onClick={() => { console.log("TODO wire"); }}>Coming soon</button>;',
        )
        rep = guard.analyze_pr("example-org/example-repo", diff)
        cats = {v["category"] for v in rep["violations"]}
        self.assertEqual(cats, {"placeholder-ui"})

    def test_flags_unwired_tauri_command_and_allows_registered_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src-tauri/src").mkdir(parents=True)
            (root / "src-tauri/src/main.rs").write_text(
                "fn main() { tauri::Builder::default().invoke_handler(tauri::generate_handler![good_cmd]); }\n",
                encoding="utf-8",
            )
            diff = _diff(
                "src-tauri/src/cmds.rs",
                "#[tauri::command]",
                "pub fn good_cmd() -> i32 { 1 }",
                "#[tauri::command]",
                "pub fn orphan_cmd() -> i32 { 2 }",
            )
            rep = guard.analyze_pr("example-org/example-repo", diff, work=root)
        self.assertEqual([(v["category"], v["line"]) for v in rep["violations"]], [("unwired-code", 4)])

    def test_ignores_clap_command_attr_in_rust_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diff = _diff(
                "crates/host/src/cli.rs",
                "use clap::Parser;",
                "#[derive(Parser)]",
                '#[command(name = "host", version)]',
                "pub struct Cli {}",
                "pub fn parse_cli() -> Cli { Cli::parse() }",
            )
            rep = guard.analyze_pr("example-org/example-repo", diff, work=root)
        self.assertEqual(rep["violations"], [])

    def test_ignores_tests_cfg_test_comments_and_supports_dismissal(self):
        diff = (
            _diff("tests/MenuTests.cs", "throw new NotImplementedException();")
            + _diff("src-tauri/src/lib.rs", "pub fn ok() -> i32 { 1 }", "#[cfg(test)]", "mod tests {", "    fn t() { todo!(); }", "}")
            + _diff("opencw/OpenCw.Ui/Clean.cs", "// Coming soon in a comment only", "public int Ok() => 1;")
        )
        rep = guard.analyze_pr("example-org/example-repo", diff)
        self.assertEqual(rep["violations"], [])

        bad = guard.analyze_pr("example-org/example-repo", _diff("opencw/OpenCw.Ui/Stub.cs", "throw new NotImplementedException();"))
        dismissed = [{"path": "opencw/OpenCw.Ui/Stub.cs", "line": 1, "status": "dismissed", "title": "Feature Complete (unfinished-stub)"}]
        st, _ = guard.status_for(bad, open_findings=dismissed)
        self.assertEqual(st, "success")

    def test_comment_free_cs_cpp_stubs_and_unwired_new_files(self):
        diff = (
            _diff("opencw/OpenCw.Ui/HudPanel.cs", 'public class HudPanel { public void Draw() { GD.PushWarning("Not implemented yet"); } }')
            + _diff("Radicle/src/c_api/foo.cpp", "int radicle_foo() { return RADICLE_ERR_NOT_IMPLEMENTED; }")
            + _diff("opencw/OpenCw.Combat/OrphanCalc.cs", "public class OrphanCalc { public int Run() => 1; }")
            + _diff("tests/OrphanCalcTests.cs", "var c = new OrphanCalc();")
            + _diff("opencw/Services/Startup/AutoWire.cs", "[ModuleInitializer] public static class AutoWire { public static void Init() {} }")
            + _diff("opencw/OpenCw.Combat/WiredCalc.cs", "public class WiredCalc { public int Run() => 2; }")
            + _diff("opencw/scripts/PlayHost.cs", "var w = new WiredCalc();")
        )
        rep = guard.analyze_pr("example-org/example-repo", diff)
        by_path = {(v["path"], v["category"]) for v in rep["violations"]}
        self.assertIn(("opencw/OpenCw.Ui/HudPanel.cs", "unfinished-stub"), by_path)
        self.assertIn(("Radicle/src/c_api/foo.cpp", "unfinished-stub"), by_path)
        self.assertIn(("opencw/OpenCw.Combat/OrphanCalc.cs", "unwired-code"), by_path)
        self.assertNotIn(("opencw/Services/Startup/AutoWire.cs", "unwired-code"), by_path)
        self.assertNotIn(("opencw/OpenCw.Combat/WiredCalc.cs", "unwired-code"), by_path)


if __name__ == "__main__":
    unittest.main()
