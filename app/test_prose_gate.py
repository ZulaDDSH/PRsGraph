import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import findings as fd
import pr_review as pr
import prose
import reviewer
from test_findings import block

ITEM = {"path": "a.py", "line": 3, "severity": "high", "kind": "correctness", "title": "Null deref in load"}
EARLIER = {"id": "F2", "path": "c.py", "line": 40, "severity": "medium", "kind": "reliability", "title": "Cache entry never expires", "status": "open"}
STATUS_PROSE = ("**Ship.**\n\nI checked the earlier findings against the code.\n- **F1:** fixed, the guard is at `a.py:9`.\n"
                "- **F2:** still open, the cache entry in `c.py:40` never expires.\n\n1. Null deref in load at `a.py:3`.\n")


class Gate(unittest.TestCase):
    def test_a_labelled_or_bold_verdict_is_a_verdict(self):
        for verdict in ("**Verdict:** Ship.", "**Verdict: Fix first.**", "Verdict: Ship.", "**Ship.**"):
            with self.subTest(verdict=verdict):
                self.assertEqual(prose.unlisted(verdict + "\n\n1. Null deref in load at `a.py:3`.\n", [ITEM]), 0)
                self.assertFalse(prose.has_prose(verdict + "\n"))

    def test_prose_next_to_numbered_findings_is_left_to_the_helper(self):
        self.assertEqual(prose.unlisted(STATUS_PROSE, [ITEM]), 0)
        self.assertEqual(prose.unlisted("I reviewed part 1 only.\n\n**Ship.**\n\n1. Null deref in load at `a.py:3`.\n", [ITEM]), 0)

    def test_exact_path_and_line_match_accepts_paraphrased_finding_title(self):
        text = ("Ship.\n\n1. `docs/code-notes/EXAMPLE-TOOLS.md:4748`: the note says BehaviourGraph.Core.csproj targets net8.0. "
                "[verified] No such project exists in the checkout; the BGS directory is absent. Fix: delete the bullet.\n")
        item = {"path": "docs/code-notes/EXAMPLE-TOOLS.md", "line": 4748, "severity": "low", "kind": "other",
                "title": "Note cites nonexistent BGS project as broken by net10.0"}
        self.assertGreater(prose.score(prose.entries(text)[0], item), 0)
        self.assertEqual(prose.unlisted(text, [item]), 0)
        wrong_file = dict(item, path="docs/other.md")
        self.assertEqual(prose.score(prose.entries(text)[0], wrong_file), 0)

    def test_a_review_with_no_verdict_or_an_unlisted_entry_is_still_rejected(self):
        self.assertGreater(prose.unlisted("Some notes.\n1. Null deref in load at `a.py:3`.\n", [ITEM]), 0)
        self.assertGreater(prose.unlisted("Ship.\n1. Null deref in load.\n2. Retry loop drops rows in `b.py:5`.\n", [ITEM]), 0)

    def test_the_helper_may_find_earlier_findings_in_the_prose_but_nothing_else(self):
        found = dict(EARLIER, title="Cache entry in c.py never expires")
        with mock.patch.object(pr, "run_claude", return_value=block(new=[ITEM, found])):
            self.assertTrue(reviewer.prose_agrees(STATUS_PROSE, [ITEM], "o/a", "sonnet", earlier=[EARLIER]))
            self.assertFalse(reviewer.prose_agrees(STATUS_PROSE, [ITEM], "o/a", "sonnet"))
        stray = {"path": "b.py", "line": 5, "severity": "medium", "kind": "other", "title": "Retry loop drops rows"}
        with mock.patch.object(pr, "run_claude", return_value=block(new=[ITEM, stray])):
            self.assertFalse(reviewer.prose_agrees(STATUS_PROSE, [ITEM], "o/a", "sonnet", earlier=[EARLIER]))
        with mock.patch.object(pr, "run_claude", return_value=block(new=[found])):
            self.assertFalse(reviewer.prose_agrees(STATUS_PROSE, [ITEM], "o/a", "sonnet", earlier=[EARLIER]))

    def test_a_second_model_settles_a_check_the_first_helper_got_wrong(self):
        stray = {"path": "b.py", "line": 5, "severity": "medium", "kind": "other", "title": "Retry loop drops rows"}
        with mock.patch.object(pr, "run_claude", side_effect=[block(new=[ITEM, stray]), block(new=[ITEM])]) as calls:
            self.assertTrue(reviewer.prose_agrees(STATUS_PROSE, [ITEM], "o/a", "opus", earlier=[EARLIER]))
        self.assertEqual([c.args[2] for c in calls.call_args_list], ["haiku", "sonnet"])
        with mock.patch.object(pr, "run_claude", side_effect=[block(new=[ITEM, stray]), block(new=[ITEM, stray])]):
            self.assertFalse(reviewer.prose_agrees(STATUS_PROSE, [ITEM], "o/a", "opus", earlier=[EARLIER]), "both models see the stray problem")
        with mock.patch.object(pr, "run_claude", side_effect=[block(new=[ITEM])]) as calls:
            self.assertTrue(reviewer.prose_agrees(STATUS_PROSE, [ITEM], "o/a", "opus", earlier=[EARLIER]))
        self.assertEqual(calls.call_count, 1, "an agreeing first answer needs no second one")

    def test_the_helper_may_split_one_numbered_finding_into_the_places_it_names(self):
        text = ("**Fix first.**\n\n1. [verified] Null deref in load at `a.py:3`. The note in `docs/a.md:12` says load never returns None, "
                "and the PR description repeats it.\n\nNothing else found.\n")
        note = {"path": "docs/a.md", "line": 12, "severity": "medium", "kind": "other", "title": "Note wrongly says load never returns None"}
        with mock.patch.object(pr, "run_claude", return_value=block(new=[ITEM, note])):
            self.assertTrue(reviewer.prose_agrees(text, [ITEM], "o/a", "opus"))
        loose = "**Fix first.**\n\nThe note in `docs/a.md:12` says load never returns None.\n\n1. [verified] Null deref in load at `a.py:3`.\n"
        with mock.patch.object(pr, "run_claude", return_value=block(new=[ITEM, note])):
            self.assertFalse(reviewer.prose_agrees(loose, [ITEM], "o/a", "opus"), "a problem only in unnumbered prose must still fail")
        with mock.patch.object(pr, "run_claude", return_value=block(new=[note])):
            self.assertFalse(reviewer.prose_agrees(text, [ITEM], "o/a", "opus"), "every listed finding must still be found")

    def test_the_helper_does_not_match_a_finding_path_as_a_substring_of_another_filename(self):
        text = "**Fix first.**\n\n1. [verified] Null deref in `data.py:3`, which calls `my_utils.py:8` and `src/utils.py:9`.\n"
        item = dict(ITEM, path="data.py")
        for path in ("a.py", "other/utils.py"):
            stray = {"path": path, "line": 5, "severity": "medium", "kind": "other", "title": "Unlisted bug"}
            with self.subTest(path=path), mock.patch.object(pr, "run_claude", return_value=block(new=[item, stray])):
                self.assertFalse(reviewer.prose_agrees(text, [item], "o/a", "opus"))

    def test_the_helper_may_split_one_finding_into_two_items_at_the_same_place(self):
        text = "**Fix first.**\n\n1. [verified] Null deref in `a.py:3`, and another check in `a.py:3`.\n"
        split = dict(ITEM, title="Another check in a.py")
        with mock.patch.object(pr, "run_claude", return_value=block(new=[ITEM, split])):
            self.assertTrue(reviewer.prose_agrees(text, [ITEM], "o/a", "opus"))

    def test_the_helper_with_line_1_matches_an_assigned_entry_on_the_same_file(self):
        text = "**Fix first.**\n\n1. [verified] `a.py` (`load`): Null deref in load.\n"
        item = dict(ITEM, line=96)
        found = {"path": "a.py", "line": 1, "severity": "medium", "kind": "other", "title": "load function crashes on null input"}
        with mock.patch.object(pr, "run_claude", return_value=block(new=[found])):
            self.assertTrue(reviewer.prose_agrees(text, [item], "o/a", "sonnet"))


RESTATED = ("**Ship.**\n\nNothing new since the last review. Two items raised by Reviewer A are still in the code:\n\n"
            "1. **[verified] Cache refill blocks the game thread (Reviewer A F2, still open)**\n   - **Where:** `c.py:41`, the refill path.\n\n"
            "2. **Lock held across await (Reviewer A F5)**\n   - **Where:** `d.py:7`.\n")
OTHER = {"id": "F5", "path": "d.py", "line": 7, "severity": "low", "kind": "reliability", "title": "Lock held across await", "status": "open"}


class Restated(Base):
    def test_numbered_entries_about_another_reviewers_open_findings_are_not_unlisted(self):
        self.assertEqual(prose.unlisted(RESTATED, [], [EARLIER, OTHER]), 0)
        with mock.patch.object(pr, "run_claude", return_value=block()) as helper:
            self.assertTrue(reviewer.prose_agrees(RESTATED, [], "o/a", "opus", earlier=[EARLIER, OTHER]))
        self.assertNotIn("Reviewer A F2", helper.call_args[0][0])

    def test_fix_first_with_only_restated_earlier_finding_is_not_unlisted(self):
        text = "Fix first.\n\n1. **[verified]** `c.py:40`: Cache entry never expires.\n"
        self.assertEqual(prose.unlisted(text, [], [EARLIER]), 0)
        self.assertTrue(reviewer.prose_agrees(text, [], "o/a", "sonnet", earlier=[EARLIER]))
        self.assertEqual(prose.unlisted("Fix first.\n", [], [EARLIER]), 0)
        self.assertGreater(prose.unlisted("Fix first.\n", [], []), 0)

    def test_an_entry_that_matches_no_earlier_finding_is_still_unlisted(self):
        self.assertGreater(prose.unlisted(RESTATED, [], [EARLIER]), 0)
        self.assertFalse(reviewer.prose_agrees(RESTATED, [], "o/a", "opus", earlier=[EARLIER]))
        self.assertGreater(prose.unlisted(RESTATED.replace("`c.py:41`", "`x.py:41`"), [], [EARLIER, OTHER]), 0)
        self.assertGreater(prose.unlisted(RESTATED.replace("`d.py:7`", "`e.py:7`"), [], [EARLIER, OTHER]), 0)

    def test_a_new_problem_in_the_prose_next_to_restated_entries_still_fails(self):
        stray = {"path": "b.py", "line": 5, "severity": "medium", "kind": "other", "title": "Retry loop drops rows"}
        with mock.patch.object(pr, "run_claude", return_value=block(new=[stray])):
            self.assertFalse(reviewer.prose_agrees(RESTATED, [], "o/a", "opus", earlier=[EARLIER, OTHER]))

    def test_two_findings_at_same_file_and_line_still_match_with_reworded_titles(self):
        text = (
            "Fix first.\n\n"
            "1. [verified] `ArchiveService.cpp:413`, `fileName`\n"
            "   - `plugin.name` is joined into `outputDir / fileName` with no traversal check.\n\n"
            "2. [verified] `ArchiveService.cpp:413`, `writeFileAtomic`\n"
            "   - Partial output files remain on disk when a later archive step fails.\n"
        )
        items = [
            {"path": "ArchiveService.cpp", "line": 413, "severity": "low", "kind": "security", "title": "Plugin name joined into output path without validation"},
            {"path": "ArchiveService.cpp", "line": 413, "severity": "medium", "kind": "correctness", "title": "Failed export leaves partially written archives"},
        ]
        reworded = [
            {"path": "ArchiveService.cpp", "line": 413, "severity": "low", "kind": "security", "title": "Unsanitized path traversal in filename"},
            {"path": "ArchiveService.cpp", "line": 413, "severity": "medium", "kind": "correctness", "title": "Half-built files left on disk after error"},
        ]
        with mock.patch.object(pr, "run_claude", return_value=block(new=reworded)):
            self.assertTrue(reviewer.prose_agrees(text, items, "o/a", "sonnet"))
        # If only one of the two same-line findings is extracted, it must still fail
        with mock.patch.object(pr, "run_claude", return_value=block(new=[reworded[0]])):
            self.assertFalse(reviewer.prose_agrees(text, items, "o/a", "sonnet"))


class Earlier(Base):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.object(pr, "DATA", self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_earlier_findings_of_every_reviewer_are_read(self):
        repo = pr.REPOS[0]
        for model, title in (("sonnet", "Cache entry never expires"), ("opus", "Lock held across await")):
            store = fd.load(repo, 7, model)
            store["findings"].append(dict(EARLIER, title=title))
            fd.save(repo, 7, model, store)
        self.assertEqual(sorted(f["title"] for f in reviewer.earlier_findings(repo, 7)), ["Cache entry never expires", "Lock held across await"])
        self.assertEqual(reviewer.earlier_findings(repo, 8), [])
        store = fd.load(repo, 7, "sonnet")
        store["findings"][0]["status"] = "resolved"
        fd.save(repo, 7, "sonnet", store)
        self.assertEqual([f["title"] for f in reviewer.earlier_findings(repo, 7)], ["Lock held across await"])


if __name__ == "__main__":
    unittest.main()
