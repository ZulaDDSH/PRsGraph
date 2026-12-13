import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pr_review import pr

import coderabbit
import findings
import freshness


MAJOR_BODY = (
    "<!-- coderabbit-ai-generated:v1 -->\n\n"
    '**<picture><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/major-16.svg" width="16" height="16" align="absmiddle" alt=""></picture> Major** · **Functional Correctness** · **Heavy lift**\n\n'
    "**Use the resolved opening quest instead of `Current.StartingQuest`.**\n\n"
    "Both production calls omit `openingQuest`.\n\n"
    "<!-- ai-agent-prompt:start -->\n<details><summary>Prompt to fix issue</summary>hidden</details>\n<!-- ai-agent-prompt:end -->\n\n"
    "<!-- cr-indicator-types:potential_issue -->\n"
    "<!-- cr-comment:v1:681dccd0ba6cfd50b9a7f83b -->\n"
)

NITPICK_BODY = (
    "<!-- coderabbit-ai-generated:v1 -->\n\n"
    '**<picture><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/neutral-16.svg" width="16" height="16" align="absmiddle" alt=""></picture> Trivial** · **Maintainability & Code Quality** · **Quick win**\n\n'
    "**Move native environment access into a Services adapter.**\n\n"
    "Keep native access in Services.\n\n"
    "<!-- cr-indicator-types:nitpick -->\n"
    "<!-- cr-comment:v1:eedf543ef78cdf0f15d5092f -->\n"
)

ADDRESSED_BODY = MAJOR_BODY + "\n✅ Addressed in commit 1234567\n"


class CodeRabbitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = pr.DATA
        self.orig_repos = list(pr.REPOS)
        pr.DATA = Path(self.tmp.name)
        pr.REPOS[:] = ["example-org/example-repo", "example-org/example-tools", "example-org/godot"]
        coderabbit._SYNCED.clear()
        coderabbit.PR = pr

    def tearDown(self):
        pr.DATA = self.orig_data
        pr.REPOS[:] = self.orig_repos
        coderabbit._SYNCED.clear()
        self.tmp.cleanup()

    def test_parse_major_and_nitpick(self):
        major = coderabbit.parse_comment({
            "id": 101,
            "user": {"login": "coderabbitai[bot]"},
            "path": "opencw/OpenCw.Papyrus/Session/SessionQuestCoordinator.cs",
            "line": 172,
            "body": MAJOR_BODY,
            "html_url": "https://github.com/example-org/example-repo/pull/3870#discussion_r101",
            "commit_id": "a" * 40,
            "created_at": "2026-12-12T20:00:00Z",
        })
        self.assertIsNotNone(major)
        self.assertEqual(major["severity"], "medium")
        self.assertEqual(major["kind"], "correctness")
        self.assertEqual(major["cr_id"], "cr:681dccd0ba6cfd50b9a7f83b")
        self.assertEqual(major["title"], "Use the resolved opening quest instead of Current.StartingQuest.")
        self.assertNotIn("Prompt to fix issue", major["detail"])
        self.assertFalse(major["addressed"])

        nit = coderabbit.parse_comment({
            "id": 102,
            "user": {"login": "coderabbitai[bot]"},
            "path": "opencw/scripts/PapyrusSessionLoader.cs",
            "line": None,
            "original_line": 205,
            "body": NITPICK_BODY,
            "html_url": "https://github.com/example-org/example-repo/pull/3868#discussion_r102",
            "original_commit_id": "b" * 40,
        })
        self.assertIsNotNone(nit)
        self.assertEqual(nit["severity"], "low")
        self.assertEqual(nit["kind"], "maintainability")
        self.assertEqual(nit["line"], 205)

        reply = coderabbit.parse_comment({
            "id": 103,
            "in_reply_to_id": 101,
            "user": {"login": "coderabbitai[bot]"},
            "path": "a.cs",
            "line": 1,
            "body": MAJOR_BODY,
        })
        self.assertIsNone(reply)

    def test_sync_pr_imports_preserves_dismissed_and_marks_addressed(self):
        repo = "example-org/example-repo"
        sha = "c" * 40
        comments = [
            {
                "id": 201,
                "user": {"login": "coderabbitai[bot]"},
                "path": "opencw/Foo.cs",
                "line": 42,
                "body": MAJOR_BODY,
                "html_url": "https://github.com/example-org/example-repo/pull/3870#discussion_r201",
                "commit_id": sha,
                "created_at": "2026-12-12T20:00:00Z",
            },
            {
                "id": 202,
                "user": {"login": "coderabbitai[bot]"},
                "path": "opencw/Bar.cs",
                "line": 9,
                "body": NITPICK_BODY,
                "html_url": "https://github.com/example-org/example-repo/pull/3870#discussion_r202",
                "commit_id": sha,
                "created_at": "2026-12-12T20:01:00Z",
            },
        ]
        reviews = [
            {
                "id": 901,
                "user": {"login": "coderabbitai[bot]"},
                "commit_id": sha,
                "submitted_at": "2026-12-12T20:02:00Z",
                "html_url": "https://github.com/example-org/example-repo/pull/3870#pullrequestreview-901",
            }
        ]

        def fake_pages(path):
            if path.endswith("/comments"):
                return comments
            if path.endswith("/reviews"):
                return reviews
            return []

        with mock.patch.object(pr, "gh_pages", side_effect=fake_pages):
            res = coderabbit.sync_pr(repo, 3870, sha=sha, base="main", base_sha="d" * 40, force=True)
        self.assertTrue(res["synced"])
        self.assertTrue(res["changed"])
        self.assertEqual(res["count"], 2)

        store = findings.load(repo, 3870, "coderabbit")
        self.assertEqual(len(store["findings"]), 2)
        self.assertEqual(store["findings"][0]["id"], "F1")
        self.assertEqual(store["findings"][0]["severity"], "medium")
        self.assertEqual(store["findings"][1]["id"], "F2")
        self.assertEqual(store["findings"][1]["severity"], "low")

        rev = pr.load_review(repo, 3870, sha, "coderabbit")
        self.assertIsNotNone(rev)
        self.assertTrue(rev["external"])
        self.assertEqual(len(rev["findings"]), 2)
        self.assertFalse(freshness.usable(rev))
        with self.assertRaises(ValueError):
            coderabbit.handle_sync({"repo": repo, "number": 3870, "sha": "../escape"})

        row = {"repo": repo, "number": 3870, "sha": sha, "base": "main", "base_sha": "d" * 40}
        self.assertEqual(pr.summary_of(row, pr.entries(row))["state"], "none")
        rf = pr.review_fields(row)
        self.assertEqual(rf["review_outcome"]["open"], 1)
        self.assertEqual(rf["review_outcome"]["by_model"], {"coderabbit": 1})
        self.assertEqual(rf["review_outcome"]["advisory"], 1)

        store["findings"][1]["status"] = "dismissed"
        findings.save(repo, 3870, "coderabbit", store)
        comments[0]["body"] = ADDRESSED_BODY
        with mock.patch.object(pr, "gh_pages", side_effect=fake_pages):
            res2 = coderabbit.sync_pr(repo, 3870, sha=sha, base="main", base_sha="d" * 40, force=True)
        self.assertTrue(res2["changed"])
        store2 = findings.load(repo, 3870, "coderabbit")
        self.assertEqual(store2["findings"][0]["status"], "resolved")
        self.assertEqual(store2["findings"][1]["status"], "dismissed")

    def test_sync_pr_marks_github_resolved_threads_and_reopens_unresolved(self):
        repo = "example-org/godot"
        sha = "e" * 40
        comments = [
            {
                "id": 301,
                "user": {"login": "coderabbitai[bot]"},
                "path": "drivers/vulkan/decoder.cpp",
                "line": 12,
                "body": MAJOR_BODY,
                "html_url": "https://github.com/example-org/godot/pull/105#discussion_r301",
                "commit_id": sha,
                "created_at": "2026-12-12T20:00:00Z",
            },
        ]

        def fake_pages(path):
            return comments if path.endswith("/comments") else []

        with mock.patch.object(pr, "gh_pages", side_effect=fake_pages), mock.patch.object(
            coderabbit.review_threads, "node_ids", return_value={301: ("PRRT_1", True)}
        ):
            res = coderabbit.sync_pr(repo, 105, sha=sha, base="main", base_sha="f" * 40, force=True)
        self.assertTrue(res["changed"])
        store = findings.load(repo, 105, "coderabbit")
        self.assertEqual(store["findings"][0]["status"], "resolved")
        self.assertEqual(store["findings"][0]["note"], "Resolved on GitHub (CodeRabbit)")

        with mock.patch.object(pr, "gh_pages", side_effect=fake_pages), mock.patch.object(
            coderabbit.review_threads, "node_ids", return_value={301: ("PRRT_1", False)}
        ):
            res2 = coderabbit.sync_pr(repo, 105, sha=sha, base="main", base_sha="f" * 40, force=True)
        self.assertTrue(res2["changed"])
        store2 = findings.load(repo, 105, "coderabbit")
        self.assertEqual(store2["findings"][0]["status"], "open")


if __name__ == "__main__":
    unittest.main()
