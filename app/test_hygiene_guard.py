import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review
from unittest import mock

import hygiene_guard as guard


def _diff(path, content="+hello\n", new=True, deleted=False):
    header = f"diff --git a/{path} b/{path}\n"
    if new:
        header += f"new file mode 100644\n--- /dev/null\n+++ b/{path}\n"
    elif deleted:
        header += f"deleted file mode 100644\n--- a/{path}\n+++ /dev/null\n"
    else:
        header += f"--- a/{path}\n+++ b/{path}\n"
    return header + "@@ -0,0 +1,1 @@\n" + content


class HygieneGuardTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(guard, "REPOS", ("example-org/example-repo", "example-org/example-tools", "example-org/example-engine"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_applies_to_configured_repos(self):
        self.assertIsNotNone(test_pr_review.pr)
        self.assertTrue(guard.applies("example-org/example-repo"))
        self.assertTrue(guard.applies("example-org/example-tools"))
        self.assertTrue(guard.applies("example-org/example-engine"))
        self.assertFalse(guard.applies("example-org/notes"))
        self.assertFalse(guard.applies("example-org/probes"))

    def test_inactive_by_default_when_unconfigured(self):
        import os
        with mock.patch.object(guard, "REPOS", ()), mock.patch.dict(os.environ, {"HYGIENE_GUARD_REPOS": ""}):
            self.assertFalse(guard.applies("example-org/example-repo"))
            self.assertFalse(guard.applies("example-org/example-tools"))
        with mock.patch.object(guard, "REPOS", ()), mock.patch.dict(os.environ, {"HYGIENE_GUARD_REPOS": "example-org/example-repo"}):
            self.assertTrue(guard.applies("example-org/example-repo"))

    def test_flags_notes_and_allows_standard_repo_docs_and_deletions(self):
        diff = (
            _diff("notes/session-handoff.md")
            + _diff("AUDIT_NOTES.md")
            + _diff("README.md", new=False)
            + _diff("docs/old_notes.md", new=False, deleted=True)
        )
        rep = guard.analyze_pr("example-org/example-repo", diff)
        self.assertEqual([(v["path"], v["category"]) for v in rep["violations"]], [
            ("AUDIT_NOTES.md", "notes-outside-example-notes"),
            ("notes/session-handoff.md", "notes-outside-example-notes"),
        ])
        state, desc = guard.status_for(rep)
        self.assertEqual(state, "failure")
        self.assertIn("notes", desc)

    def test_flags_probes_and_allows_engine_reflection_probe_and_dismissal(self):
        diff = (
            _diff("probes/AudioLagProbe.cs")
            + _diff("tools/DoorProbeRunner.cs")
            + _diff("opencw/Services/Rendering/ReflectionProbe.cs")
            + _diff("scene/3d/reflection_probe.cpp")
            + _diff("Radicle/bindings/csharp/tests/abi_layout_probe.cpp")
            + _diff(".github/notes/plan.md")
        )
        rep = guard.analyze_pr("example-org/example-engine", diff)
        self.assertEqual([(v["path"], v["category"]) for v in rep["violations"]], [
            ("probes/AudioLagProbe.cs", "probes-outside-example-probes"),
            ("tools/DoorProbeRunner.cs", "probes-outside-example-probes"),
        ])
        state, desc = guard.status_for(rep)
        self.assertEqual(state, "failure")
        self.assertIn("probes", desc)

        dismissed = [
            {"path": "probes/AudioLagProbe.cs", "title": "Repo Hygiene (probes-outside-example-probes): Probe file", "status": "dismissed"},
            {"path": "tools/DoorProbeRunner.cs", "title": "Repo Hygiene (probes-outside-example-probes): Probe file", "status": "dismissed"},
        ]
        state2, desc2 = guard.status_for(rep, open_findings=dismissed)
        self.assertEqual(state2, "success")
        self.assertIn("dismissed", desc2)

    def test_flags_new_loose_root_files_and_allows_standard_root_configs(self):
        diff = (
            _diff("scratch.py")
            + _diff("dump.json")
            + _diff("Cargo.toml")
            + _diff("Directory.Build.props")
            + _diff("App.sln")
            + _diff(".editorconfig")
            + _diff("LEGAL.md")
            + _diff("tools/helper.py")
            + _diff("legacy_root.txt", new=False)
        )
        rep = guard.analyze_pr("example-org/example-repo", diff)
        self.assertEqual([(v["path"], v["category"]) for v in rep["violations"]], [
            ("dump.json", "loose-root-file"),
            ("scratch.py", "loose-root-file"),
        ])
        state, desc = guard.status_for(rep)
        self.assertEqual(state, "failure")
        self.assertIn("2 loose root file(s)", desc)
        dismissed = [
            {"path": "dump.json", "title": "Repo Hygiene (loose-root-file): Loose root-level file", "status": "dismissed"},
            {"path": "scratch.py", "title": "Repo Hygiene (loose-root-file): Loose root-level file", "status": "dismissed"},
        ]
        state2, _ = guard.status_for(rep, open_findings=dismissed)
        self.assertEqual(state2, "success")

    def test_open_move_prs_creates_target_pr_for_notes_and_probes(self):
        import base64
        import json
        from unittest import mock

        diff = _diff("notes/plan.md") + _diff("probes/LagProbe.cs")
        rep = guard.analyze_pr("example-org/example-repo", diff)
        writes = []

        def fake_gh(path):
            if path.endswith("/git/ref/heads/main"):
                return json.dumps({"object": {"sha": "1" * 40}})
            if path == "/repos/example-org/example-repo/pulls/42":
                return json.dumps({"state": "open", "head": {"sha": "a" * 40, "ref": "feat/x", "repo": {"full_name": "example-org/example-repo"}}})
            if path == f"/repos/example-org/example-repo/git/commits/{'a' * 40}":
                return json.dumps({"tree": {"sha": "t" * 40}})
            if "example-repo/contents/" in path:
                return json.dumps({"content": base64.b64encode(b"hello").decode()})
            if "/contents/example-repo/" in path:
                import urllib.error
                raise urllib.error.HTTPError(path, 404, "not found", {}, None)
            if "/pulls?state=open" in path:
                return json.dumps([])
            return json.dumps({})

        def fake_write(method, path, payload):
            writes.append((method, path, payload))
            if path.endswith("/pulls"):
                repo_part = path.split("/repos/", 1)[1].split("/pulls", 1)[0]
                return json.dumps({"html_url": f"https://github.com/{repo_part}/pull/99"}).encode("utf-8")
            if path.endswith("/git/trees"):
                return json.dumps({"sha": "2" * 40}).encode("utf-8")
            if path.endswith("/git/commits"):
                return json.dumps({"sha": "3" * 40}).encode("utf-8")
            return b"{}"

        with mock.patch.object(test_pr_review.pr, "configured", return_value={"github": True}), \
                mock.patch.object(test_pr_review.pr, "gh", side_effect=fake_gh), \
                mock.patch.object(test_pr_review.pr, "gh_write", side_effect=fake_write), \
                mock.patch.object(guard, "save"):
            moved = guard.open_move_prs("example-org/example-repo", 42, "a" * 40, rep)

        self.assertEqual(moved, {
            "example-org/notes": "https://github.com/example-org/notes/pull/99",
            "example-org/probes": "https://github.com/example-org/probes/pull/99",
        })
        self.assertEqual(rep.get("cleanup_commit"), "3" * 40)
        self.assertTrue(any(m == "POST" and p == "/repos/example-org/notes/pulls" for m, p, _ in writes))
        self.assertTrue(any(m == "POST" and p == "/repos/example-org/probes/pulls" for m, p, _ in writes))
        self.assertTrue(any(m == "PATCH" and p == "/repos/example-org/example-repo/git/refs/heads/feat/x" for m, p, _ in writes))


if __name__ == "__main__":
    unittest.main()
