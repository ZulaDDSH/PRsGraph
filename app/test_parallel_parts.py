import re
import threading
import time
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import diffplan
import pr_review as pr
import reviewer

HUNK = "@@ -1,2 +1,2 @@\n" + "".join(f"+line {i} of the change\n" for i in range(40))


def file_diff(path, hunks):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n" + "".join(hunks)


class SplitBigFiles(unittest.TestCase):
    def test_a_big_file_is_cut_by_default(self):
        diff = file_diff("big.cs", [HUNK] * 20)
        plan = diffplan.plan(diff, 3000, 10)
        self.assertEqual(plan["partial"], ["big.cs"])
        self.assertEqual(len(plan["parts"]), 1)

    def test_a_big_file_is_divided_between_hunks_over_several_parts(self):
        diff = file_diff("big.cs", [HUNK] * 20) + file_diff("small.cs", [HUNK])
        plan = diffplan.plan(diff, 3000, 20, split_big=True)
        self.assertEqual((plan["partial"], plan["uncovered"], plan["complete"]), ([], [], True))
        self.assertGreater(len(plan["parts"]), 3)
        self.assertTrue(all(len(p) <= 3000 for p in plan["parts"]))
        self.assertTrue(all(p.startswith("diff --git a/") for p in plan["parts"]))
        self.assertEqual(sum(p.count("+line ") for p in plan["parts"]), 21 * 40)

    def test_a_single_huge_hunk_is_cut_into_hunks_with_correct_line_numbers(self):
        huge = "\n".join(["@@ -0,0 +1,3000 @@"] + [f"+row {i}" for i in range(1, 3001)]) + "\n"
        plan = diffplan.plan(file_diff("new.cs", [huge]), 3000, 50, split_big=True)
        self.assertEqual((plan["partial"], plan["complete"]), ([], True))
        heads = [line for p in plan["parts"] for line in p.splitlines() if line.startswith("@@")]
        self.assertGreater(len(heads), 3)
        expect_new, total = 1, 0
        for head in heads:
            m = diffplan.HUNK_HEAD.match(head)
            self.assertEqual(int(m.group(2)), expect_new)
            count = int(re.search(r"\+\d+,(\d+) @@", head).group(1))
            expect_new += count
            total += count
        self.assertEqual(total, 3000)
        self.assertTrue(all(len(p) <= 3000 for p in plan["parts"]))

    def test_cut_hunk_tracks_removed_and_context_lines(self):
        hunk = "\n".join(["@@ -10,5 +10,4 @@ def f():", " a", "-b", "-c", "+d", " e", " f"]) + "\n"
        cut = diffplan.cut_hunk(hunk, 12)
        self.assertGreater(len(cut), 1)
        self.assertEqual(cut[0].splitlines()[0], "@@ -10,3 +10,2 @@ def f():")
        self.assertEqual(sum(int(re.search(r"-\d+,(\d+) ", c).group(1)) for c in cut), 5)
        self.assertEqual(sum(int(re.search(r"\+\d+,(\d+) ", c).group(1)) for c in cut), 4)

    def test_parts_beyond_the_limit_are_listed_as_uncovered(self):
        plan = diffplan.plan(file_diff("big.cs", [HUNK] * 20), 3000, 2, split_big=True)
        self.assertEqual(len(plan["parts"]), 2)
        self.assertEqual(plan["uncovered"], ["big.cs"])


class RunParts(unittest.TestCase):
    def test_parts_run_at_the_same_time_and_come_back_in_order(self):
        gate = threading.Barrier(3, timeout=5)

        def run(i):
            gate.wait()
            return i * 10
        self.assertEqual(reviewer.run_parts(3, run, 3), [0, 10, 20])

    def test_one_worker_runs_them_one_after_another(self):
        now, peak, lock = [0], [0], threading.Lock()

        def run(i):
            with lock:
                now[0] += 1
                peak[0] = max(peak[0], now[0])
            time.sleep(0.02)
            with lock:
                now[0] -= 1
            return i
        self.assertEqual(reviewer.run_parts(4, run, 1), [0, 1, 2, 3])
        self.assertEqual(peak[0], 1)

    def test_a_failing_part_fails_the_review(self):
        def run(i):
            if i == 1:
                raise RuntimeError("part 2 failed")
            return i
        with self.assertRaisesRegex(RuntimeError, "part 2 failed"):
            reviewer.run_parts(3, run, 3)

    def test_worker_threads_share_the_jobs_progress_trace_and_give_it_back(self):
        seen = []
        trace = object()
        reviewer.run_parts(2, lambda i: seen.append(reviewer.progress.current()), 2, trace)
        self.assertEqual(seen, [trace, trace])
        self.assertIsNone(reviewer.progress.current())


class BigMerge(Base):
    def test_a_long_set_of_part_reviews_is_joined_without_another_model_call(self):
        texts = ["x" * 10_000] * 4
        with mock.patch.object(pr, "run_claude", mock.Mock(side_effect=AssertionError("no merge call"))):
            out = reviewer.merge(texts)
        self.assertIn("## Part 4 of 4", out)

    def test_a_short_set_preserves_every_part_without_a_model_rewrite(self):
        with mock.patch.object(pr, "run_claude", mock.Mock(side_effect=AssertionError("no merge call"))) as claude:
            self.assertEqual(reviewer.merge(["1. Issue A", "1. Issue B"]), "## Part 1 of 2\n\n1. Issue A\n\n## Part 2 of 2\n\n1. Issue B")
        claude.assert_not_called()


class Sizes(unittest.TestCase):
    def test_opencode_parts_are_small_and_many_and_claude_parts_scale_for_large_prs(self):
        self.assertEqual(reviewer.OPENCODE_PART_CHARS, 20_000)
        self.assertEqual(reviewer.OPENCODE_MAX_PARTS, 40)
        self.assertEqual((reviewer.MAX_PARTS, pr.MAX_DIFF), (25, 180_000))
        self.assertGreaterEqual(reviewer.MAX_PARTS * pr.MAX_DIFF, 30_000 * 80, "a 30,000-line pull request fits in the Claude parts")


if __name__ == "__main__":
    unittest.main()
