import base64
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review
import autofix


class AutofixTests(unittest.TestCase):
    def test_apply_edits_to_text_bottom_up_and_preserves_eol(self):
        src = "line1\r\nline2\r\nline3\r\nline4\r\n"
        out = autofix.apply_edits_to_text(src, [
            {"path": "a.cs", "start_line": 2, "end_line": 2, "replacement": "fixed2"},
            {"path": "a.cs", "start_line": 4, "end_line": 4, "replacement": "fixed4a\nfixed4b"},
        ])
        self.assertEqual(out, "line1\r\nfixed2\r\nline3\r\nfixed4a\r\nfixed4b\r\n")

    def test_apply_edits_rejects_overlap_and_oob(self):
        with self.assertRaises(ValueError):
            autofix.apply_edits_to_text("a\nb\nc\n", [
                {"path": "a.cs", "start_line": 1, "end_line": 2, "replacement": "x"},
                {"path": "a.cs", "start_line": 2, "end_line": 3, "replacement": "y"},
            ])
        with self.assertRaises(ValueError):
            autofix.apply_edits_to_text("a\nb\n", [
                {"path": "a.cs", "start_line": 1, "end_line": 5, "replacement": "x"},
            ])

    def test_apply_suggestions_creates_single_atomic_commit(self):
        pr = test_pr_review.pr
        sha = "a" * 40
        new_sha = "b" * 40
        writes = []

        def fake_gh(path):
            if path == "/repos/o/a/pulls/7":
                return json.dumps({
                    "state": "open",
                    "head": {"sha": sha, "ref": "feat/test", "repo": {"full_name": "o/a"}},
                })
            if "/contents/src/foo.cs" in path:
                return json.dumps({"type": "file", "content": base64.b64encode(b"one\ntwo\nthree\n").decode()})
            if path == f"/repos/o/a/git/commits/{sha}":
                return json.dumps({"tree": {"sha": "t" * 40}})
            return json.dumps({})

        def fake_write(method, path, payload):
            writes.append((method, path, payload))
            if path.endswith("/git/blobs"):
                return json.dumps({"sha": "1" * 40}).encode("utf-8")
            if path.endswith("/git/trees"):
                return json.dumps({"sha": "2" * 40}).encode("utf-8")
            if path.endswith("/git/commits"):
                return json.dumps({"sha": new_sha}).encode("utf-8")
            return b"{}"

        with mock.patch.object(pr, "configured", return_value={"github": True}), \
                mock.patch.object(pr, "gh", side_effect=fake_gh), \
                mock.patch.object(pr, "gh_write", side_effect=fake_write):
            res = autofix.apply_suggestions("o/a", 7, sha, [
                {"path": "src/foo.cs", "start_line": 2, "end_line": 2, "replacement": "TWO", "note": "Fix casing"},
            ], commit_message="fix: uppercase two")

        self.assertTrue(res["committed"])
        self.assertEqual(res["sha"], new_sha)
        self.assertEqual(res["files"], ["src/foo.cs"])
        self.assertTrue(any(m == "PATCH" and p == "/repos/o/a/git/refs/heads/feat/test" and d["force"] is False for m, p, d in writes))


if __name__ == "__main__":
    unittest.main()
