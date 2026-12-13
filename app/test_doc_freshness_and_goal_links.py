"""Unit tests for app/doc_freshness.py (Feature #6) and app/goal_links.py (Feature #3)."""
import unittest

import doc_freshness as df
import goal_links as gl


class TestDocFreshness(unittest.TestCase):
    def test_extract_code_refs_basic_and_dedup(self):
        md = """
        See `src/OpenCw.Core/PlayHost.cs` and app/pr_review.py:42 for details.
        Also check `engine/render.h#L10-L25`, `FooBar.cs`, and `src\\OpenCw.Core\\PlayHost.cs`.
        """
        refs = df.extract_code_refs(md)
        self.assertEqual(
            refs,
            ["src/OpenCw.Core/PlayHost.cs", "app/pr_review.py", "engine/render.h", "FooBar.cs"],
        )

    def test_extract_code_refs_ignores_urls_images_and_non_code(self):
        md = """
        Link: https://github.com/org/repo/blob/main/src/fake.py
        Another: http://example.com/app/test.js
        Image: ![diagram](assets/arch.png)
        Files: notes.md, diagram.svg, report.pdf, archive.zip
        Real file: `app/goals.py`
        """
        refs = df.extract_code_refs(md)
        self.assertEqual(refs, ["app/goals.py"])

    def test_extract_code_refs_caps_at_80(self):
        md = "\n".join(f"`src/mod_{i}.py`" for i in range(120))
        refs = df.extract_code_refs(md)
        self.assertEqual(len(refs), 80)
        self.assertEqual(refs[0], "src/mod_0.py")
        self.assertEqual(refs[-1], "src/mod_79.py")

    def test_extract_code_refs_empty_and_none(self):
        self.assertEqual(df.extract_code_refs(""), [])
        self.assertEqual(df.extract_code_refs(None), [])

    def test_check_doc_freshness_stale_missing_explicit_path(self):
        known = {"src/OpenCw.Core/PlayHost.cs", "app/pr_review.py"}
        res = df.check_doc_freshness(
            "d1",
            "spec.md",
            "Uses `src/OpenCw.Core/PlayHost.cs` and `src/OpenCw.Core/Deleted.cs`.",
            known,
        )
        self.assertEqual(res["status"], "stale")
        self.assertEqual(res["missing_refs"], ["src/OpenCw.Core/Deleted.cs"])
        self.assertEqual(res["drifted_refs"], [])
        self.assertEqual(res["touched_by_prs"], [])

    def test_check_doc_freshness_drifted_via_recent_pr(self):
        known = {"src/OpenCw.Core/PlayHost.cs", "app/pr_review.py"}
        recent = {"src/OpenCw.Core/PlayHost.cs": ["org/repo#42", "org/repo#43"]}
        res = df.check_doc_freshness(
            "d2",
            "arch.md",
            "Touches `PlayHost.cs` and `app/pr_review.py`.",
            known,
            recent_pr_files=recent,
        )
        self.assertEqual(res["status"], "drifted")
        self.assertEqual(res["missing_refs"], [])
        self.assertEqual(res["drifted_refs"], ["PlayHost.cs"])
        self.assertEqual(res["touched_by_prs"], ["org/repo#42", "org/repo#43"])

    def test_check_doc_freshness_fresh_with_suffix_and_basename(self):
        known = {"repo/src/OpenCw.Core/PlayHost.cs", "repo/engine/render.h"}
        res = df.check_doc_freshness(
            "d3",
            "guide.md",
            "Check `src/OpenCw.Core/PlayHost.cs` and `render.h`.",
            known,
            recent_pr_files={"repo/other.py": ["org/repo#99"]},
        )
        self.assertEqual(res["status"], "fresh")
        self.assertEqual(res["missing_refs"], [])
        self.assertEqual(res["drifted_refs"], [])

    def test_check_doc_freshness_untracked_when_no_refs_or_no_known_files(self):
        res_no_refs = df.check_doc_freshness("d4", "notes.md", "Just meeting notes.", {"app/goals.py"})
        self.assertEqual(res_no_refs["status"], "untracked")

        res_no_graph = df.check_doc_freshness("d5", "spec.md", "See `app/goals.py`.", set())
        self.assertEqual(res_no_graph["status"], "untracked")
        self.assertEqual(res_no_graph["refs_found"], ["app/goals.py"])

    def test_scan_all_docs_summary_and_upload_shape(self):
        known = {"app/goals.py", "app/chat.py"}
        recent = {"app/chat.py": ["pr-review#12"]}
        docs = [
            {"id": "u1", "name": "fresh.md", "text": "See `app/goals.py`."},
            {"doc_id": "u2", "filename": "drift.md", "text": "See `app/chat.py`."},
            {"id": "u3", "name": "stale.md", "text": "See `app/removed.py`."},
            {"id": "u4", "name": "notes.md", "text": "No code paths here."},
        ]
        out = df.scan_all_docs(docs, known, recent_pr_files=recent)
        self.assertEqual(out["summary"], {"fresh": 1, "drifted": 1, "stale": 1, "untracked": 1})
        self.assertEqual(out["docs"]["u1"]["status"], "fresh")
        self.assertEqual(out["docs"]["u2"]["status"], "drifted")
        self.assertEqual(out["docs"]["u3"]["status"], "stale")
        self.assertEqual(out["docs"]["u4"]["status"], "untracked")


class TestGoalLinks(unittest.TestCase):
    def test_extract_goal_refs_variants_and_dedup(self):
        text = "Implements goal:abc123def456, GOAL#g-2, and #goal/Phase_3 plus goal:ABC123DEF456."
        self.assertEqual(gl.extract_goal_refs(text), ["abc123def456", "g-2", "Phase_3"])
        self.assertEqual(gl.extract_goal_refs(""), [])
        self.assertEqual(gl.extract_goal_refs("notagoal:123"), [])

    def test_match_prs_to_goals_ref_and_link_and_suggestions(self):
        goals = [
            {
                "id": "g1",
                "title": "Ship Docs Freshness",
                "owner": "alice",
                "links": [
                    {"kind": "pr", "id": "org/pr-review#101", "label": "PR #101"},
                    {"kind": "url", "id": "https://git.example.com/org/pr-review/pulls/102", "label": "PR #102"},
                ],
                "segments": [
                    {
                        "id": "s1",
                        "title": "Backend",
                        "milestones": [
                            {"id": "m1", "title": "Write extractor", "done": True},
                            {"id": "m2", "title": "Wire API route", "done": False},
                        ],
                    }
                ],
            },
            {
                "id": "g2",
                "title": "Completed Goal [owner: @bob]",
                "segments": [
                    {
                        "id": "s2",
                        "title": "All",
                        "milestones": [{"id": "m3", "title": "Finish it", "done": True}],
                    }
                ],
            },
            {
                "id": "g3",
                "title": "Archived Goal",
                "owner": "alice",
                "archived": True,
                "segments": [
                    {
                        "id": "s3",
                        "title": "Old",
                        "milestones": [{"id": "m4", "title": "Never mind", "done": False}],
                    }
                ],
            },
        ]
        prs = [
            {
                "repo": "org/pr-review",
                "number": 101,
                "title": "Add freshness scanner (goal:g1)",
                "body": "",
                "url": "https://git.example.com/org/pr-review/pulls/101",
                "state": "merged",
                "merged": True,
                "author": "alice",
            },
            {
                "repo": "org/pr-review",
                "number": 102,
                "title": "Frontend freshness badges",
                "body": "Follow-up work",
                "url": "https://git.example.com/org/pr-review/pulls/102",
                "state": "open",
                "merged": False,
                "author": "alice",
            },
            {
                "repo": "org/pr-review",
                "number": 103,
                "title": "Polish #goal/g2",
                "body": "Also mentions goal#g3",
                "url": "https://git.example.com/org/pr-review/pulls/103",
                "state": "closed",
                "merged": True,
                "author": "bob",
            },
        ]

        res = gl.match_prs_to_goals(goals, prs)

        # g1 matched PR #101 (both ref and link, deduplicated) and PR #102 (link)
        self.assertEqual(len(res["by_goal"]["g1"]), 2)
        self.assertEqual(res["by_goal"]["g1"][0]["number"], 101)
        self.assertEqual(res["by_goal"]["g1"][0]["via"], "both")
        self.assertEqual(res["by_goal"]["g1"][1]["number"], 102)
        self.assertEqual(res["by_goal"]["g1"][1]["via"], "link")

        # Only g1 gets a suggestion (g2 is already 100% done, g3 is archived, PR #102 is still open)
        self.assertEqual(len(res["suggestions"]), 1)
        sug = res["suggestions"][0]
        self.assertEqual(sug["goal_id"], "g1")
        self.assertEqual(sug["pr_repo"], "org/pr-review")
        self.assertEqual(sug["pr_number"], 101)
        self.assertEqual(sug["next_milestone_id"], "m2")
        self.assertEqual(sug["next_milestone_text"], "Wire API route")

        # Velocity per owner
        self.assertEqual(
            res["velocity"]["alice"],
            {
                "active_goals": 1,
                "done_goals": 0,
                "total_milestones": 2,
                "done_milestones": 1,
                "linked_open_prs": 1,
                "linked_merged_prs": 1,
                "pct": 50,
            },
        )
        self.assertEqual(
            res["velocity"]["bob"],
            {
                "active_goals": 0,
                "done_goals": 1,
                "total_milestones": 1,
                "done_milestones": 1,
                "linked_open_prs": 0,
                "linked_merged_prs": 1,
                "pct": 100,
            },
        )

    def test_unassigned_owner_and_empty_milestones_velocity(self):
        goals = [{"id": "g9", "title": "Loose goal", "segments": []}]
        res = gl.match_prs_to_goals(goals, [])
        self.assertEqual(
            res["velocity"]["unassigned"],
            {
                "active_goals": 1,
                "done_goals": 0,
                "total_milestones": 0,
                "done_milestones": 0,
                "linked_open_prs": 0,
                "linked_merged_prs": 0,
                "pct": 0,
            },
        )


if __name__ == "__main__":
    unittest.main()
