import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pr_review import pr

import fo4ide_boundary_audit
import fo4ide_boundary_guard


class Fo4IdeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = pr.DATA
        pr.DATA = Path(self.tmp.name)
        fo4ide_boundary_guard.PR = pr
        fo4ide_boundary_audit.PR = pr
        fo4ide_boundary_guard.PUBLISHED.clear()

    def tearDown(self):
        pr.DATA = self.orig_data
        fo4ide_boundary_guard.PUBLISHED.clear()
        self.tmp.cleanup()

    def test_opt_in_by_default_and_enabled_via_env(self):
        with mock.patch.dict(os.environ, {"FO4IDE_BOUNDARY_REPOS": ""}, clear=False):
            self.assertFalse(fo4ide_boundary_guard.applies("example-org/example-tools"))
            rep = fo4ide_boundary_guard.analyze_pr("example-org/example-tools", "")
            self.assertFalse(rep["applies"])
        with mock.patch.dict(os.environ, {"FO4IDE_BOUNDARY_REPOS": "example-org/example-tools"}, clear=False):
            self.assertTrue(fo4ide_boundary_guard.applies("example-org/example-tools"))
            self.assertFalse(fo4ide_boundary_guard.applies("example-org/other-repo"))

    def test_flags_native_and_web_violations_and_ignores_tests(self):
        diff = (
            "diff --git a/PluginEditTool/native/src/plugin/BadEdit.cpp b/PluginEditTool/native/src/plugin/BadEdit.cpp\n"
            "--- a/PluginEditTool/native/src/plugin/BadEdit.cpp\n"
            "+++ b/PluginEditTool/native/src/plugin/BadEdit.cpp\n"
            "@@ -1,2 +1,6 @@\n"
            "+void mutate(Record& r) {\n"
            "+    r.subrecords.push_back(member);\n"
            "+    std::ifstream in(path, std::ios::binary);\n"
            "+    if (name == \"Fallout4.esm\") return;\n"
            "+}\n"
            "diff --git a/PluginEditTool/web/src/Editors/quest/questModel.ts b/PluginEditTool/web/src/Editors/quest/questModel.ts\n"
            "--- a/PluginEditTool/web/src/Editors/quest/questModel.ts\n"
            "+++ b/PluginEditTool/web/src/Editors/quest/questModel.ts\n"
            "@@ -1,1 +1,4 @@\n"
            "+export const FLAGS = [{ bit: 0x02, label: 'Run on start' }];\n"
            "+export const WORKER_SOURCE = 'self.onmessage = () => {}';\n"
            "diff --git a/PluginEditTool/web/src/Editors/quest/questModel.test.ts b/PluginEditTool/web/src/Editors/quest/questModel.test.ts\n"
            "--- a/PluginEditTool/web/src/Editors/quest/questModel.test.ts\n"
            "+++ b/PluginEditTool/web/src/Editors/quest/questModel.test.ts\n"
            "@@ -1,1 +1,2 @@\n"
            "+export const TEST_FLAGS = [{ bit: 0x02, label: 'Run on start' }];\n"
        )
        with mock.patch.dict(os.environ, {"FO4IDE_BOUNDARY_REPOS": "example-org/example-tools"}, clear=False):
            rep = fo4ide_boundary_guard.analyze_pr("example-org/example-tools", diff)
        self.assertTrue(rep["applies"])
        cats = {v["category"] for v in rep["violations"]}
        self.assertEqual(cats, {"raw-subrecord-bytes", "direct-fo4-binary-io", "hardcoded-bethesda-list", "fo4-bitflags-in-web", "web-domain-engine"})
        self.assertFalse(any("questModel.test.ts" in v["path"] for v in rep["violations"]))

        state, desc = fo4ide_boundary_guard.status_for(rep)
        self.assertEqual(state, "failure")
        self.assertIn("5 violation(s)", desc)

        dismissed = [{"path": v["path"], "line": v["line"], "status": "dismissed"} for v in rep["violations"]]
        state2, _ = fo4ide_boundary_guard.status_for(rep, open_findings=dismissed)
        self.assertEqual(state2, "success")

    def test_whole_repo_audit_scans_plugin_edit_tool(self):
        root = Path(self.tmp.name) / "repo"
        (root / "PluginEditTool/native/src/archive").mkdir(parents=True)
        (root / "PluginEditTool/web/src/Editors/quest").mkdir(parents=True)
        (root / "PluginEditTool/native/src/archive/Archive.cpp").write_text(
            'void f() { std::ifstream s("Fallout4.esm", std::ios::binary); }\n',
            encoding="utf-8",
        )
        (root / "PluginEditTool/web/src/Editors/quest/q.ts").write_text(
            "export const F = [{ bit: 0x01, label: 'Interior' }];\n",
            encoding="utf-8",
        )
        saved = {}
        report = {"repo": "example-org/example-tools", "scope": "", "findings": []}
        fo4ide_boundary_audit.audit(root, report, lambda r: saved.update(r))
        self.assertEqual(saved["files_scanned"], 2)
        cats = {v["category"] for v in saved["findings"]}
        self.assertEqual(cats, {"direct-fo4-binary-io", "hardcoded-bethesda-list", "fo4-bitflags-in-web"})

    def test_flags_tauri_rust_shell_violations_and_ignores_target(self):
        diff = (
            "diff --git a/PluginEditTool/src-tauri/src/loader.rs b/PluginEditTool/src-tauri/src/loader.rs\n"
            "--- a/PluginEditTool/src-tauri/src/loader.rs\n"
            "+++ b/PluginEditTool/src-tauri/src/loader.rs\n"
            "@@ -1,1 +1,5 @@\n"
            "+pub fn read_hdr(r: &mut Cursor<&[u8]>) -> u32 {\n"
            "+    let _f = std::fs::File::open(\"Fallout4.esm\");\n"
            "+    r.read_u32()\n"
            "+}\n"
            "diff --git a/PluginEditTool/src-tauri/target/debug/gen.rs b/PluginEditTool/src-tauri/target/debug/gen.rs\n"
            "--- a/PluginEditTool/src-tauri/target/debug/gen.rs\n"
            "+++ b/PluginEditTool/src-tauri/target/debug/gen.rs\n"
            "@@ -1,1 +1,2 @@\n"
            "+let _f = std::fs::File::open(\"Fallout4.esm\");\n"
        )
        with mock.patch.dict(os.environ, {"FO4IDE_BOUNDARY_REPOS": "example-org/example-tools"}, clear=False):
            rep = fo4ide_boundary_guard.analyze_pr("example-org/example-tools", diff)
        cats = {v["category"] for v in rep["violations"]}
        self.assertEqual(cats, {"raw-subrecord-bytes", "direct-fo4-binary-io", "hardcoded-bethesda-list"})
        self.assertFalse(any("target/" in v["path"] for v in rep["violations"]))

    def test_allows_host_plumbing_binary_io_and_flags_radicle_host_leaks(self):
        diff = (
            "diff --git a/PluginEditTool/native/src/SettingsOpenCode.cpp b/PluginEditTool/native/src/SettingsOpenCode.cpp\n"
            "--- a/PluginEditTool/native/src/SettingsOpenCode.cpp\n"
            "+++ b/PluginEditTool/native/src/SettingsOpenCode.cpp\n"
            "@@ -1,1 +1,3 @@\n"
            "+std::ifstream cfg(\"settings.json\", std::ios::binary);\n"
            "diff --git a/PluginEditTool/native/src/AssistantService.cpp b/PluginEditTool/native/src/AssistantService.cpp\n"
            "--- a/PluginEditTool/native/src/AssistantService.cpp\n"
            "+++ b/PluginEditTool/native/src/AssistantService.cpp\n"
            "@@ -1,1 +1,3 @@\n"
            "+std::ifstream bad(\"Fallout4.esm\", std::ios::binary);\n"
            "diff --git a/Radicle/src/plugin/BadHostLeak.cpp b/Radicle/src/plugin/BadHostLeak.cpp\n"
            "--- a/Radicle/src/plugin/BadHostLeak.cpp\n"
            "+++ b/Radicle/src/plugin/BadHostLeak.cpp\n"
            "@@ -1,1 +1,4 @@\n"
            "+ICoreWebView2* view = nullptr;\n"
            "+const char* cfg = \"settings.json\";\n"
            "diff --git a/Radicle/src/lib.rs b/Radicle/src/lib.rs\n"
            "--- a/Radicle/src/lib.rs\n"
            "+++ b/Radicle/src/lib.rs\n"
            "@@ -1,1 +1,3 @@\n"
            "+use tauri::Manager;\n"
        )
        with mock.patch.dict(os.environ, {"FO4IDE_BOUNDARY_REPOS": "example-org/example-tools"}, clear=False):
            rep = fo4ide_boundary_guard.analyze_pr("example-org/example-tools", diff)
        self.assertFalse(any("SettingsOpenCode.cpp" in v["path"] for v in rep["violations"]), rep["violations"])
        self.assertTrue(any("AssistantService.cpp" in v["path"] and v["category"] == "direct-fo4-binary-io" for v in rep["violations"]))
        rad_leaks = [v for v in rep["violations"] if v["category"] == "radicle-host-leak"]
        self.assertEqual(len(rad_leaks), 3, rep["violations"])

    def test_covers_rust_host_crates_and_frontend_while_allowing_radicle_ffi(self):
        diff = (
            "diff --git a/PluginEditTool/rust-host/crates/fo4ide-host/src/rpc.rs b/PluginEditTool/rust-host/crates/fo4ide-host/src/rpc.rs\n"
            "--- a/PluginEditTool/rust-host/crates/fo4ide-host/src/rpc.rs\n"
            "+++ b/PluginEditTool/rust-host/crates/fo4ide-host/src/rpc.rs\n"
            "@@ -1,1 +1,3 @@\n"
            "+let _f = std::fs::File::open(\"Fallout4.esm\");\n"
            "diff --git a/PluginEditTool/rust-host/crates/radicle-ffi/src/lib.rs b/PluginEditTool/rust-host/crates/radicle-ffi/src/lib.rs\n"
            "--- a/PluginEditTool/rust-host/crates/radicle-ffi/src/lib.rs\n"
            "+++ b/PluginEditTool/rust-host/crates/radicle-ffi/src/lib.rs\n"
            "@@ -1,1 +1,3 @@\n"
            "+let _n = u32::from_le_bytes(buf);\n"
            "diff --git a/PluginEditTool/rust-host/frontend/src/App.tsx b/PluginEditTool/rust-host/frontend/src/App.tsx\n"
            "--- a/PluginEditTool/rust-host/frontend/src/App.tsx\n"
            "+++ b/PluginEditTool/rust-host/frontend/src/App.tsx\n"
            "@@ -1,1 +1,3 @@\n"
            "+export const FLAGS = [{ bit: 0x02, label: 'Run on start' }];\n"
        )
        with mock.patch.dict(os.environ, {"FO4IDE_BOUNDARY_REPOS": "example-org/example-tools"}, clear=False):
            rep = fo4ide_boundary_guard.analyze_pr("example-org/example-tools", diff)
        paths = {v["path"] for v in rep["violations"]}
        self.assertIn("PluginEditTool/rust-host/crates/fo4ide-host/src/rpc.rs", paths)
        self.assertIn("PluginEditTool/rust-host/frontend/src/App.tsx", paths)
        self.assertNotIn("PluginEditTool/rust-host/crates/radicle-ffi/src/lib.rs", paths)

    def test_ignores_rust_std_hasher_in_endpoint_plumbing(self):
        diff = (
            "diff --git a/PluginEditTool/rust-host/crates/fo4ide-host/src/endpoint.rs b/PluginEditTool/rust-host/crates/fo4ide-host/src/endpoint.rs\n"
            "--- a/PluginEditTool/rust-host/crates/fo4ide-host/src/endpoint.rs\n"
            "+++ b/PluginEditTool/rust-host/crates/fo4ide-host/src/endpoint.rs\n"
            "@@ -1,1 +1,4 @@\n"
            "+hasher.write_u32(pid);\n"
            "+*chunk = hasher.finish().to_le_bytes();\n"
        )
        with mock.patch.dict(os.environ, {"FO4IDE_BOUNDARY_REPOS": "example-org/example-tools"}, clear=False):
            rep = fo4ide_boundary_guard.analyze_pr("example-org/example-tools", diff)
        self.assertEqual(rep["violations"], [])


if __name__ == "__main__":
    unittest.main()
