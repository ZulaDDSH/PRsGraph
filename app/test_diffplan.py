import json
import io
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from test_pr_review import Base, SHA, NO_FINDINGS  # sets REPOS before pr_review is imported
import diffplan
import pr_review as pr


def fdiff(path, body_chars=100):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+" + "x" * body_chars + "\n"


class Plan(unittest.TestCase):
    def test_small_diff_is_one_complete_part(self):
        d = fdiff("a.cs") + fdiff("b.cs")
        cov = diffplan.plan(d, 10_000, 4)
        self.assertEqual((cov["parts"], cov["complete"], cov["skipped"], diffplan.coverage_note(cov)), ([d], True, [], ""))
        self.assertEqual([f[0] for f in cov["files"]], ["a.cs", "b.cs"])
        self.assertEqual(cov["files"][0][1:], (1, 1))

    def test_noise_is_skipped_and_the_rest_fits_one_part(self):
        d = fdiff("a.cs", 50) + fdiff("package-lock.json", 5000)
        cov = diffplan.plan(d, 1000, 4)
        self.assertEqual((len(cov["parts"]), cov["skipped"], cov["complete"]), (1, ["package-lock.json"], False))
        self.assertNotIn("package-lock", cov["parts"][0])
        self.assertIn("`package-lock.json`", diffplan.coverage_note(cov))
        self.assertIs(diffplan.summary(cov)["complete"], False)

    def test_skipped_files_make_a_large_diff_incomplete_but_the_same_files_in_a_small_diff_do_not(self):
        for path in ("app.min.js", "dist/bundle.js", "logo.svg"):
            small = diffplan.plan(fdiff("a.cs", 50) + fdiff(path, 50), 10_000, 4)
            self.assertEqual((small["skipped"], small["complete"]), ([], True), path)
            large = diffplan.plan(fdiff("a.cs", 50) + fdiff(path, 5000), 1000, 4)
            self.assertEqual((large["skipped"], large["complete"]), ([path], False), path)

    def test_lines_that_look_like_file_headers_are_counted_inside_a_hunk(self):
        text = "diff --git a/c.cpp b/c.cpp\n--- a/c.cpp\n+++ b/c.cpp\n@@ -1,3 +1,3 @@\n ctx\n--- gone\n+++ added\n+real\n-old\n"
        self.assertEqual(diffplan.count_lines(text), (2, 2))
        self.assertEqual(diffplan.plan(text, 10_000, 4)["files"], [("c.cpp", 2, 2)])
        self.assertEqual(diffplan.count_lines("diff --git a/n b/n\n--- a/n\n+++ b/n\n" + diffplan.NOPATCH + "\n"), (0, 0))

    def test_note_for_a_prompt_that_sees_one_part_names_the_hidden_files(self):
        cov = diffplan.plan("".join(fdiff(f"f{i}.cs", 400) for i in range(6)), 1000, 4)
        note = diffplan.coverage_note(cov, shown=0)
        self.assertNotIn("reviewed in", note)
        self.assertIn("`f2.cs`", note)
        self.assertNotIn("`f0.cs`", note)
        self.assertIn("3 parts", diffplan.coverage_note(cov))

    def test_splits_into_parts_without_losing_or_cutting_files(self):
        files = [fdiff(f"f{i}.cs", 400) for i in range(6)]
        cov = diffplan.plan("".join(files), 1000, 4)
        self.assertEqual(len(cov["parts"]), 3)
        self.assertEqual("".join(cov["parts"]), "".join(files))
        self.assertTrue(cov["complete"])
        self.assertIn("3 parts", diffplan.coverage_note(cov))

    def test_one_huge_file_is_cut_and_listed(self):
        cov = diffplan.plan(fdiff("big.cs", 5000) + fdiff("s.cs", 10), 1000, 4)
        self.assertEqual((cov["partial"], cov["complete"]), (["big.cs"], False))
        self.assertTrue(all(len(p) <= 1000 for p in cov["parts"]))
        self.assertIn("`big.cs`", diffplan.coverage_note(cov))

    def test_more_files_than_parts_are_listed_as_uncovered(self):
        files = [fdiff(f"f{i}.cs", 400) for i in range(10)]
        cov = diffplan.plan("".join(files), 1000, 2)
        self.assertEqual(len(cov["parts"]), 2)
        self.assertEqual((cov["uncovered"], cov["complete"]), (["f4.cs", "f5.cs", "f6.cs", "f7.cs", "f8.cs", "f9.cs"], False))
        self.assertEqual(diffplan.summary(cov)["uncovered_count"], 6)

    def test_paths_with_spaces_and_no_diff_text(self):
        self.assertEqual(diffplan.split_files(fdiff("a dir/b.cs"))[0][0], "a dir/b.cs")
        self.assertEqual(diffplan.plan("", 100, 4)["parts"], [""])


class HugePullRequest(Base):
    def test_fallback_paths_round_trip_without_forging_file_headers(self):
        import reviewer
        names = ["line\nbreak.py", "tab\tname.py", 'quote"name.py', "back\\slash.py", "caf\u00e9/\u732b.py",
                 "x\ndiff --git a/forged.py b/forged.py\n+++ b/forged.py"]
        patch = "@@ -1 +1 @@\n-old\n+new"
        for status in ("modified", "added", "removed", "renamed"):
            for has_patch in (True, False):
                with self.subTest(status=status, has_patch=has_patch):
                    files = [dict({"filename": name, "previous_filename": "old/" + name, "status": status},
                                  **({"patch": patch} if has_patch else {})) for name in names]
                    with mock.patch.object(pr, "gh", self.gh(files)):
                        diff = reviewer.fetch_diff("o/a", 1)
                    parts = diffplan.split_files(diff)
                    self.assertEqual([name for name, _ in parts], names)
                    self.assertEqual(sum(line.startswith("diff --git ") for line in diff.splitlines()), len(names))
                    for name, chunk in parts:
                        before, after = diffplan.quote("a/old/" + name), diffplan.quote("b/" + name)
                        self.assertIn("--- " + ("/dev/null" if status == "added" else before) + "\n", chunk)
                        self.assertIn("+++ " + ("/dev/null" if status == "removed" else after) + "\n", chunk)
                        if status == "renamed":
                            self.assertIn("rename from " + diffplan.quote("old/" + name) + "\nrename to " + diffplan.quote(name) + "\n", chunk)
                        self.assertIn(patch if has_patch else diffplan.NOPATCH, chunk)
                        self.assertEqual(diffplan.unquote(diffplan.quote(name)[1:-1]), name)
                    plan = diffplan.plan(diff, 100000, 4)
                    self.assertEqual(plan["nopatch"], [] if has_patch or status == "removed" else names)

    def gh(self, files):
        def gh(path, accept=None):
            if accept and "diff" in accept:
                raise urllib.error.HTTPError("u", 406, "Not Acceptable", {}, io.BytesIO(b"too big"))
            page = int(path.rsplit("page=", 1)[1])
            return json.dumps(files[(page - 1) * 100:page * 100]).encode()
        return gh

    def test_diff_is_rebuilt_from_the_file_listing_across_pages(self):
        import reviewer
        patch = "@@ -1 +1 @@\n-a\n+b"
        files = [{"filename": f"f{i}.cs", "patch": patch} for i in range(250)] + [{"filename": "big.cs"}, {"filename": "new.cs", "previous_filename": "old.cs", "patch": patch}]
        with mock.patch.object(pr, "gh", self.gh(files)):
            diff = reviewer.fetch_diff("o/a", 1)
        got = diffplan.split_files(diff)
        self.assertEqual((len(got), got[0][0], got[-1][0]), (252, "f0.cs", "new.cs"))
        self.assertIn("diff --git a/old.cs b/new.cs", diff)
        cov = diffplan.plan(diff, 10_000_000, 4)
        self.assertEqual((cov["nopatch"], cov["complete"]), (["big.cs"], False))
        self.assertIn("GitHub gave no diff", diffplan.coverage_note(cov))

    def test_rebuilt_diff_preserves_file_status_even_without_a_patch(self):
        import reviewer
        files = [{"filename": "new.py", "status": "added", "patch": "@@ -0,0 +1 @@\n+x"},
                 {"filename": "gone.py", "status": "removed", "patch": "@@ -1 +0,0 @@\n-x"},
                 {"filename": "after.py", "previous_filename": "before.py", "status": "renamed"},
                 {"filename": "image.png", "status": "added"}]
        with mock.patch.object(pr, "gh", self.gh(files)):
            parts = dict(diffplan.split_files(reviewer.fetch_diff("o/a", 1)))
        self.assertIn("--- /dev/null\n+++ b/new.py", parts["new.py"])
        self.assertIn("--- a/gone.py\n+++ /dev/null", parts["gone.py"])
        self.assertIn("rename from before.py\nrename to after.py", parts["after.py"])
        self.assertIn(diffplan.NOPATCH, parts["after.py"])
        self.assertIn("--- /dev/null\n+++ b/image.png", parts["image.png"])
        self.assertIn(diffplan.NOPATCH, parts["image.png"])

    def test_other_http_errors_still_fail_and_images_without_patch_make_it_incomplete(self):
        import reviewer
        err = urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b""))
        with mock.patch.object(pr, "gh", mock.Mock(side_effect=err)):
            with self.assertRaises(urllib.error.HTTPError):
                reviewer.fetch_diff("o/a", 1)
        png = "diff --git a/x.png b/x.png\n--- a/x.png\n+++ b/x.png\n" + diffplan.NOPATCH + "\n"
        cov = diffplan.plan(fdiff("a.cs") + png, 10_000, 4)
        self.assertEqual((cov["nopatch"], cov["complete"]), (["x.png"], False))
        self.assertIn("`x.png`", diffplan.coverage_note(cov))

    def test_ordinary_binary_diff_markers_are_missing_patches(self):
        for marker in ("Binary files a/x.png and b/x.png differ", "GIT binary patch\nliteral 10\nzc$@"):
            binary = f"diff --git a/x.png b/x.png\nindex 1..2 100644\n{marker}\n"
            small = diffplan.plan(fdiff("a.cs") + binary, 10_000, 4)
            self.assertEqual((small["nopatch"], small["complete"]), (["x.png"], False), marker)
            large = diffplan.plan(fdiff("a.cs", 50) + fdiff("b.cs", 5000) + binary, 1000, 4)
            self.assertEqual((large["skipped"], large["nopatch"], large["complete"]), (["x.png"], [], False), marker)
        plain = diffplan.plan(fdiff("a.cs") + "diff --git a/b.cs b/b.cs\nrename from a\nrename to b\n", 10_000, 4)
        self.assertEqual((plain["nopatch"], plain["complete"]), ([], True))

    def test_a_deleted_binary_counts_as_reviewed_but_an_added_or_changed_one_does_not(self):
        gone = "diff --git a/w/a.tar.gz b/w/a.tar.gz\ndeleted file mode 100644\nindex 1..0\nBinary files a/w/a.tar.gz and /dev/null differ\n"
        added = "diff --git a/w/b.tar.gz b/w/b.tar.gz\nnew file mode 100644\nindex 0..1\nBinary files /dev/null and b/w/b.tar.gz differ\n"
        changed = "diff --git a/w/c.tar.gz b/w/c.tar.gz\nindex 1..2 100644\nBinary files a/w/c.tar.gz and b/w/c.tar.gz differ\n"
        literal = "diff --git a/w/d.zip b/w/d.zip\ndeleted file mode 100644\nindex 1..0\nGIT binary patch\nliteral 0\nHcmV?d00001\n"
        for diff in (gone, gone + literal):
            small = diffplan.plan(fdiff("a.cs") + diff, 10_000, 4)
            self.assertEqual((small["nopatch"], small["complete"]), ([], True))
            large = diffplan.plan(fdiff("a.cs", 600) + fdiff("b.cs", 600) + diff, 1000, 4)
            self.assertEqual((len(large["parts"]) > 1, large["skipped"], large["nopatch"], large["complete"]), (True, [], [], True))
            self.assertIn("w/a.tar.gz", "".join(large["parts"]))
        self.assertEqual(diffplan.plan(gone, 10_000, 4)["complete"], True)
        for diff, path in ((added, "w/b.tar.gz"), (changed, "w/c.tar.gz")):
            cov = diffplan.plan(fdiff("a.cs") + gone + diff, 10_000, 4)
            self.assertEqual((cov["nopatch"], cov["complete"]), ([path], False))
        zip_changed = "diff --git a/w/e.zip b/w/e.zip\nindex 1..2 100644\nBinary files a/w/e.zip and b/w/e.zip differ\n"
        large = diffplan.plan(fdiff("a.cs", 50) + fdiff("b.cs", 5000) + literal + zip_changed, 1000, 4)
        self.assertEqual((large["skipped"], large["complete"]), (["w/e.zip"], False))

    def test_a_removed_file_without_a_patch_in_the_rebuilt_diff_counts_as_reviewed(self):
        import reviewer
        files = [{"filename": "a.cs", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"},
                 {"filename": "docs/arch.tar.gz", "status": "removed"},
                 {"filename": "docs/new.tar.gz", "status": "added"}]
        with mock.patch.object(pr, "gh", self.gh(files)):
            diff = reviewer.fetch_diff("o/a", 1)
        cov = diffplan.plan(diff, 10_000, 4)
        self.assertEqual((cov["nopatch"], cov["complete"]), (["docs/new.tar.gz"], False))
        with mock.patch.object(pr, "gh", self.gh(files[:2])):
            diff = reviewer.fetch_diff("o/a", 1)
        self.assertEqual(diffplan.plan(diff, 10_000, 4)["complete"], True)

    def test_removed_reads_only_the_header_before_the_first_hunk(self):
        self.assertTrue(diffplan.removed("diff --git a/x b/x\n--- a/x\n+++ /dev/null\n" + diffplan.NOPATCH + "\n"))
        self.assertFalse(diffplan.removed("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+++ /dev/null\n"))
        self.assertFalse(diffplan.removed("diff --git a/x b/x\nindex 1..2 100644\nBinary files a/x and b/x differ\n"))

    def test_only_binary_assets_helper_allows_media_assets_without_marking_code_complete(self):
        png = "diff --git a/x.png b/x.png\n--- a/x.png\n+++ b/x.png\n" + diffplan.NOPATCH + "\n"
        self.assertTrue(diffplan.only_binary_assets(diffplan.plan(fdiff("a.cs") + png, 10_000, 4)))
        lock = "diff --git a/package-lock.json b/package-lock.json\n--- a/package-lock.json\n+++ b/package-lock.json\n+x\n"
        self.assertFalse(diffplan.only_binary_assets(diffplan.plan(fdiff("a.cs", 50) + fdiff("b.cs", 5000) + lock, 1000, 4)))

    def test_pure_renames_with_zero_changes_do_not_produce_nopatch(self):
        import reviewer
        files = [
            {"filename": "new/Foo.cs", "previous_filename": "old/Foo.cs", "status": "renamed", "additions": 0, "deletions": 0, "changes": 0},
            {"filename": "new/Bar.cs", "previous_filename": "old/Bar.cs", "status": "renamed", "additions": 5, "deletions": 2, "changes": 7},
        ]
        with mock.patch.object(pr, "gh", self.gh(files)):
            diff = reviewer.fetch_diff("o/a", 1)
        cov = diffplan.plan(diff, 100_000, 4)
        self.assertEqual(cov["nopatch"], ["new/Bar.cs"])
        self.assertIn("similarity index 100%", diff)
        self.assertNotIn(diffplan.NOPATCH, dict(diffplan.split_files(diff))["new/Foo.cs"])

    def test_backfill_diff_replaces_nopatch_via_local_git_diff_and_skips_binary_only(self):
        import reviewer
        base_sha, head_sha = "1" * 40, "2" * 40
        meta = {"head": {"sha": head_sha}, "base": {"sha": base_sha}}
        missing = f"diff --git a/old/big.cs b/src/big.cs\nrename from old/big.cs\nrename to src/big.cs\n--- a/old/big.cs\n+++ b/src/big.cs\n{diffplan.NOPATCH}\n"
        diff = fdiff("src/ok.cs", 50) + missing
        plan = diffplan.plan(diff, 100_000, 4, split_big=True)
        self.assertEqual(plan["nopatch"], ["src/big.cs"])
        real_patch = fdiff("src/big.cs", 80)
        called = []

        def fake_git_diff(repo, b, h, paths=None):
            called.append((repo, b, h, paths))
            return real_patch

        with mock.patch.object(pr, "git_diff", fake_git_diff):
            updated, new_plan = reviewer.backfill_diff("o/a", meta, diff, plan, opencode=False)
        self.assertEqual(called, [("o/a", base_sha, head_sha, ["src/big.cs", "old/big.cs"])])
        self.assertEqual((new_plan["nopatch"], new_plan["complete"]), ([], True))
        self.assertIn("+xxxxxxxx", updated)

        # Binary-only nopatch should NOT trigger git_diff
        png = "diff --git a/x.png b/x.png\n--- a/x.png\n+++ b/x.png\n" + diffplan.NOPATCH + "\n"
        bplan = diffplan.plan(fdiff("a.cs", 50) + png, 100_000, 4, split_big=True)
        with mock.patch.object(pr, "git_diff", mock.Mock(side_effect=AssertionError("should not run"))):
            _, same = reviewer.backfill_diff("o/a", meta, fdiff("a.cs", 50) + png, bplan, opencode=False)
        self.assertEqual(same["nopatch"], ["x.png"])

    def test_only_ignorable_allows_generated_bindings_and_lockfiles_but_not_dist(self):
        gen = fdiff("a.cs", 50) + fdiff("RadicleNative.g.cs", 5000)
        self.assertTrue(diffplan.only_ignorable(diffplan.plan(gen, 1000, 4)))
        lock = fdiff("a.cs", 50) + fdiff("package-lock.json", 5000) + fdiff("Cargo.lock", 5000)
        self.assertTrue(diffplan.only_ignorable(diffplan.plan(lock, 1000, 4)))
        dist = fdiff("a.cs", 50) + fdiff("dist/app.min.js", 5000)
        self.assertFalse(diffplan.only_ignorable(diffplan.plan(dist, 1000, 4)))

    def test_code_files_are_prioritized_before_docs_when_overflowing_max_parts(self):
        diff = fdiff("docs/huge1.md", 600) + fdiff("docs/huge2.md", 600) + fdiff("src/core.cs", 600)
        cov = diffplan.plan(diff, 1000, 1)
        self.assertIn("src/core.cs", cov["parts"][0])
        self.assertEqual(cov["uncovered"], ["docs/huge1.md", "docs/huge2.md"])

    def test_compact_doc_diff_shrinks_long_prose_edits_and_preserves_changes_and_line_ranges(self):
        pad = "word " * 120  # 600 chars
        old_line = f"{pad}Radicle/tests/foo_test.cpp{pad}"
        new_line = f"{pad}Radicle/tests/forms/foo_test.cpp{pad}"
        ctx_line = "context " * 40
        doc = (
            "diff --git a/docs/code-notes/Radicle.md b/docs/code-notes/Radicle.md\n"
            "--- a/docs/code-notes/Radicle.md\n+++ b/docs/code-notes/Radicle.md\n"
            f"@@ -10,3 +10,3 @@\n {ctx_line}\n-{old_line}\n+{new_line}\n"
        )
        compacted = diffplan.compact_doc_diff(doc)
        self.assertLess(len(compacted), len(doc) // 4)
        self.assertIn("Radicle/tests/foo_test.cpp", compacted)
        self.assertIn("Radicle/tests/forms/foo_test.cpp", compacted)
        self.assertEqual(diffplan.count_lines(compacted), (1, 1))
        self.assertEqual(diffplan.hunk_ranges(compacted), diffplan.hunk_ranges(doc))


class MultiPartJob(Base):
    def go(self, diff):
        prompts = []

        def fake_gh(path, accept=None):
            if accept and "diff" in accept:
                return diff.encode()
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 9, "additions": 1, "deletions": 0}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            prompts.append((system[:30], prompt))
            return "Ship." + NO_FINDINGS

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": False})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude), \
                mock.patch.object(pr, "checkout", lambda *a: tmp), mock.patch.object(pr, "MAX_DIFF", 1000):
            pr.run_job("o/a", 1, SHA, "sonnet", "medium")
        return pr.load_review("o/a", 1, SHA, "sonnet"), prompts

    def test_large_diff_is_reviewed_in_parts_and_joined_with_coverage(self):
        review, prompts = self.go("".join(fdiff(f"f{i}.cs", 400) for i in range(6)))
        self.assertEqual(len(prompts), 3)
        self.assertTrue(any("part 1 of 3" in p[1] for p in prompts))
        self.assertTrue(any("f5.cs +1 -1" in p[1] for p in prompts))
        self.assertTrue(review["text"].startswith("## Part 1 of 3\n\nShip."))
        self.assertIn("## Part 3 of 3", review["text"])
        self.assertIn("### Coverage", review["text"])
        self.assertEqual((review["truncated"], review["coverage"]["parts"], review["coverage"]["complete"]), (False, 3, True))

    def test_single_large_file_splits_across_parts_for_claude_instead_of_marking_partial(self):
        hunks = "".join(f"@@ -{i * 10 + 1},2 +{i * 10 + 1},2 @@\n-old{i}\n+{'x' * 300}\n" for i in range(6))
        big = f"diff --git a/big.cs b/big.cs\n--- a/big.cs\n+++ b/big.cs\n{hunks}"
        review, prompts = self.go(big)
        self.assertGreater(len(prompts), 1)
        self.assertEqual((review["coverage"]["partial"], review["coverage"]["complete"], review["truncated"]), ([], True, False))

    def test_uncovered_files_mark_the_review_incomplete(self):
        review, _ = self.go("".join(fdiff(f"f{i}.cs", 400) for i in range(5 * pr.reviewer.MAX_PARTS)))
        self.assertTrue(review["truncated"])
        self.assertGreater(review["coverage"]["uncovered_count"], 0)
        self.assertIn("Not reviewed", review["text"])

    def test_a_skipped_file_makes_the_saved_review_incomplete_only_in_a_large_diff(self):
        large, _ = self.go(fdiff("a.cs", 300) + fdiff("dist/app.min.js", 2000))
        self.assertEqual((large["truncated"], large["coverage"]["skipped"], large["coverage"]["complete"]), (True, ["dist/app.min.js"], False))
        self.assertIn("skipped, so not reviewed", large["text"])
        small, _ = self.go(fdiff("a.cs", 50) + fdiff("dist/app.min.js", 50))
        self.assertEqual((small["truncated"], small["coverage"]["skipped"]), (False, []))

    def test_small_diff_is_still_single_pass_without_coverage_section(self):
        review, prompts = self.go(fdiff("a.cs", 50))
        self.assertEqual((len(prompts), review["text"], review["truncated"]), (1, "Ship.", False))


if __name__ == "__main__":
    unittest.main()
