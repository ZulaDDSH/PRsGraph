import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review
del test_pr_review
import bloat_audit


class BloatAuditTests(unittest.TestCase):
    def test_detects_all_six_bloat_and_dead_code_categories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "tests").mkdir()

            dup_body = "\n".join(f"    let value_{i} = compute_step(input, {i});" for i in range(16))
            (root / "src/main.rs").write_text(
                "mod active_a;\nmod active_b;\nfn main() { active_a::run(); active_b::run(); }\n",
                encoding="utf-8",
            )
            (root / "src/active_a.rs").write_text(
                "#[allow(dead_code)]\n"
                "pub fn run() {\n"
                + dup_body + "\n"
                + "\n".join(f"// let old_{i} = foo({i});" for i in range(12)) + "\n"
                "    todo!();\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "src/active_b.rs").write_text(
                "pub fn run() {\n" + dup_body + "\n}\n",
                encoding="utf-8",
            )
            (root / "src/orphan_helper.rs").write_text(
                "pub struct UnusedWidget { pub x: i32 }\n"
                "impl UnusedWidget {\n"
                "    pub fn a(&self) -> i32 { self.x + 1 }\n"
                "    pub fn b(&self) -> i32 { self.x + 2 }\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "src/trivial_stub.cs").write_text(
                "namespace Demo;\npublic class Tiny {}\n",
                encoding="utf-8",
            )
            (root / "tests/test_ignored.rs").write_text(
                "#[allow(dead_code)]\nfn t() { todo!(); }\n",
                encoding="utf-8",
            )

            saved = {}
            report = {"repo": "example-org/example-repo", "scope": "", "findings": []}
            bloat_audit.audit(root, report, lambda r: saved.update(r))

        cats = {v["category"] for v in saved["findings"]}
        self.assertEqual(cats, set(bloat_audit.CATEGORIES), saved["findings"])
        self.assertFalse(any("tests/" in v["path"] for v in saved["findings"]))
        self.assertFalse(any(v["path"] == "src/main.rs" and v["category"] == "orphan-file" for v in saved["findings"]))


if __name__ == "__main__":
    unittest.main()
