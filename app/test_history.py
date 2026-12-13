import os
import time
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import history
import pr_review as pr


SHA = "a" * 40
OTHER = "b" * 40


def review(text="Fix first", finished=100, **kw):
    return dict({"state": "done", "model": "sonnet", "effort": "medium", "text": text, "started": finished - 5, "finished": finished, "title": "T", "posted": None}, **kw)


class History(Base):
    def test_rerun_archives_the_replaced_review_and_keeps_both_in_history(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review("first", 100, posted={"url": "http://c/1", "at": 1}))
        pr.save_review("o/a", 1, SHA, "sonnet", review("second", 200))
        items = history.scan()
        self.assertEqual([(i["finished"], i["replaced"], i["posted_url"]) for i in items], [(200, False, ""), (100, True, "http://c/1")])
        code, old = history.item_route("id=" + items[1]["id"])
        self.assertEqual((code, old["text"]), (200, "first"))

    def test_failed_and_structured_only_reviews_are_archived_when_replaced(self):
        pr.save_review("o/a", 1, SHA, "sonnet", {"state": "failed", "error": "x", "finished": 50})
        pr.save_review("o/a", 1, SHA, "sonnet", review("", 60, suggestions=[{"path": "a.py", "line": 1, "code": "x"}]))
        pr.save_review("o/a", 1, SHA, "sonnet", review("ok", 70))
        self.assertEqual([(i["state"], i["finished"], i["replaced"]) for i in history.scan()], [("done", 70, False), ("done", 60, True), ("failed", 50, True)])

    def test_attempts_finished_in_the_same_second_or_instant_are_all_kept(self):
        for text, finished in (("one", 100.2), ("two", 100.2), ("three", 100.9), ("four", 100.9)):
            pr.save_review("o/a", 1, SHA, "sonnet", review(text, finished))
        items = history.scan()
        self.assertEqual(sorted(i["replaced"] for i in items), [False, True, True, True])
        texts = {history.item_route("id=" + i["id"])[1]["text"] for i in items}
        self.assertEqual(texts, {"one", "two", "three", "four"})

    def test_archiving_the_same_attempt_twice_does_not_duplicate_it(self):
        old = review("one", 100)
        history.archive("o/a", 1, SHA, "sonnet", old)
        history.archive("o/a", 1, SHA, "sonnet", old)
        self.assertEqual(len(history.scan()), 1)

    def test_lists_old_commits_closed_prs_commands_and_fills_missing_titles(self):
        pr.save_review("o/a", 7, SHA, "opus", review("one", 10, model="opus"))
        pr.save_review("o/a", 7, OTHER, "haiku", review("two", 20, model="haiku", title=""))
        pr.save_review("o/b", 3, SHA, "sonnet", review("three", 30))
        pr.DATA.joinpath("commands", "o__a").mkdir(parents=True)
        pr.write_json(pr.DATA / "commands" / "o__a" / f"7-{SHA[:12]}-ask-sonnet.json", {"kind": "ask", "state": "done", "text": "ans", "question": "why?", "finished": 40})
        items = history.scan()
        self.assertEqual([(i["type"], i["repo"], i["number"], i["model"]) for i in items],
                         [("ask", "o/a", 7, "sonnet"), ("review", "o/b", 3, "sonnet"), ("review", "o/a", 7, "haiku"), ("review", "o/a", 7, "opus")])
        self.assertEqual({i["title"] for i in items if i["number"] == 7}, {"T"})

    def test_unknown_repo_folders_and_junk_files_are_ignored(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review())
        junk = pr.DATA / "reviews" / "x__y"
        junk.mkdir(parents=True)
        pr.write_json(junk / f"1-{SHA[:12]}-sonnet.json", review())
        pr.write_json(pr.DATA / "reviews" / "o__a" / "notes.json", review())
        self.assertEqual(len(history.scan()), 1)

    def test_item_route_rejects_bad_ids_and_other_data(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review())
        pr.write_json(pr.DATA / "settings.json", {"secret": 1})
        for ident in ("../settings.json", "settings.json", "reviews/o__a/../../settings.json", "reviews/o__a/x.json/", "history/o__a/%2e%2e.json", "", "reviews//1.json"):
            self.assertEqual(history.item_route("id=" + ident)[0], 400, ident)
        self.assertEqual(history.item_route("id=reviews/o__a/9-" + SHA[:12] + ".json")[0], 404)
        self.assertEqual(history.item_route(f"id=reviews/o__a/1-{SHA[:12]}-sonnet.json")[0], 200)

    def test_old_history_errors_are_scrubbed(self):
        secret = "private-value-123456"
        pr.save_review("o/a", 1, SHA, "sonnet", review(error=secret))
        with mock.patch.object(pr, "secret_values", return_value=[secret]):
            _, data = history.item_route(f"id=reviews/o__a/1-{SHA[:12]}-sonnet.json")
        self.assertNotIn(secret, data["error"])

    def test_coverage_flag_is_exposed(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review(truncated=True, coverage={"complete": False}))
        self.assertFalse(history.scan()[0]["complete"])


    def newer(self, path, age):
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))

    def test_removed_repositories_and_unreadable_files_do_not_crowd_out_configured_results(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review("keep", 100))
        self.newer(pr.review_file("o/a", 1, SHA, "sonnet"), 1000)
        gone = pr.DATA / "reviews" / "x__gone"
        for n in range(5):
            pr.write_json(gone / f"{n + 1}-{SHA[:12]}-sonnet.json", review("removed", 200 + n))
            self.newer(gone / f"{n + 1}-{SHA[:12]}-sonnet.json", n)
        folder = pr.DATA / "reviews" / "o__a"
        for name in (f"7-{SHA[:12]}-opus.json", f"8-{SHA[:12]}-opus.json", "notes.json"):
            (folder / name).write_text("{not json")
            self.newer(folder / name, 5)
        with mock.patch.object(history, "MAX_ITEMS", 3):
            items, more = history.listing()
        self.assertEqual([(i["repo"], i["number"]) for i in items], [("o/a", 1)])
        self.assertFalse(more)

    def test_the_limit_counts_only_visible_entries_and_truncation_is_disclosed(self):
        for n in range(1, 5):
            pr.save_review("o/a", n, SHA, "sonnet", review(f"r{n}", 100 + n))
            self.newer(pr.review_file("o/a", n, SHA, "sonnet"), 100 - n)
        with mock.patch.object(history, "MAX_ITEMS", 3):
            items, more = history.listing()
            code, body = history.list_route("")
        self.assertEqual(([i["number"] for i in items], more), ([4, 3, 2], True))
        self.assertEqual((code, body["truncated"], len(body["items"])), (200, True, 3))
        with mock.patch.object(history, "MAX_ITEMS", 4):
            self.assertEqual(history.list_route("")[1]["truncated"], False)

    def test_a_newer_title_wins_over_an_older_one_whatever_the_file_times(self):
        pr.save_review("o/a", 7, SHA, "opus", review("one", 10, model="opus", title="Old title"))
        pr.save_review("o/a", 7, OTHER, "haiku", review("two", 20, model="haiku", title="New title"))
        pr.save_review("o/a", 7, "c" * 40, "sonnet", review("three", 30, title=""))
        self.newer(pr.review_file("o/a", 7, SHA, "opus"), 0)
        self.newer(pr.review_file("o/a", 7, OTHER, "haiku"), 500)
        self.assertEqual([i["title"] for i in history.scan() if i["sha"] == "c" * 12], ["New title"])

    def test_the_cut_keeps_the_newest_finished_even_when_an_old_record_was_touched_later(self):
        for n in range(1, 5):
            pr.save_review("o/a", n, SHA, "sonnet", review(f"r{n}", 100 + n))
            self.newer(pr.review_file("o/a", n, SHA, "sonnet"), 1000 + n)
        self.newer(pr.review_file("o/a", 1, SHA, "sonnet"), 0)
        with mock.patch.object(history, "MAX_ITEMS", 3):
            items, more = history.listing()
        self.assertEqual(([i["number"] for i in items], more), ([4, 3, 2], True))

    def test_other_repositories_activity_does_not_crowd_out_a_requested_repository(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review("keep", 10))
        for n in range(5):
            pr.save_review("o/b", n + 1, SHA, "sonnet", review("busy", 100 + n))
        with mock.patch.object(history, "MAX_ITEMS", 3):
            items, more = history.listing(["o/a"])
        self.assertEqual(([(i["repo"], i["number"]) for i in items], more), ([("o/a", 1)], False))

    def test_a_repository_that_is_no_longer_configured_can_still_be_listed_by_name(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review("kept", 10))
        with mock.patch.object(pr, "REPOS", ["o/b"]):
            self.assertEqual(history.scan(), [])
            self.assertEqual([(i["repo"], i["state"]) for i in history.listing(["o/a"], unlimited=True)[0]], [("o/a", "done")])

    def test_a_rewritten_record_is_read_again(self):
        pr.save_review("o/a", 1, SHA, "sonnet", review("one", 10, title="First"))
        self.assertEqual(history.scan()[0]["title"], "First")
        pr.save_review("o/a", 1, SHA, "sonnet", review("one", 10, title="Other", posted={"url": "http://c/1", "at": 1}))
        self.assertEqual({i["title"] for i in history.scan()}, {"Other", "First"})

    def test_the_item_route_returns_the_saved_suggestions(self):
        found = [{"path": "a.py", "line": 3, "code": "x = 1"}]
        pr.save_review("o/a", 1, SHA, "sonnet", review("one", 10, suggestions=found))
        self.assertEqual(history.item_route(f"id=reviews/o__a/1-{SHA[:12]}-sonnet.json")[1]["suggestions"], found)
        pr.save_review("o/a", 2, SHA, "sonnet", review("two", 10))
        self.assertEqual(history.item_route(f"id=reviews/o__a/2-{SHA[:12]}-sonnet.json")[1]["suggestions"], [])

    def test_low_findings_aggregates_open_low_issues(self):
        import findings
        store = {"next": 5, "rounds": [], "findings": [
            {"id": "F1", "status": "open", "severity": "low", "kind": "maintainability", "path": "a.cs", "line": 10, "title": "Minor helper duplication", "history": [{"at": 200}]},
            {"id": "F2", "status": "resolved", "severity": "low", "kind": "style", "path": "a.cs", "line": 20, "title": "Already cleaned up", "history": [{"at": 150}]},
            {"id": "F3", "status": "open", "severity": "high", "kind": "correctness", "path": "a.cs", "line": 30, "title": "Real crash bug", "history": [{"at": 250}]},
            {"id": "F4", "status": "dismissed", "severity": "low", "kind": "docs", "path": "a.cs", "line": 40, "title": "Dismissed note", "history": [{"at": 100}]},
        ]}
        findings.save("o/a", 42, "sonnet", store)
        code, body = history.low_findings_route("")
        self.assertEqual(code, 200)
        self.assertEqual([i["id"] for i in body["items"]], ["F1"])
        self.assertEqual(body["counts"], {"open": 1, "resolved": 1, "dismissed": 1})
        code2, body2 = history.low_findings_route("all=1")
        self.assertEqual(code2, 200)
        self.assertEqual({i["id"] for i in body2["items"]}, {"F1", "F2", "F4"})

    def test_spaghetti_guard_ignores_switch_cases_and_csharp_nullables(self):
        import spaghetti_guard
        cases = "\n".join(f"        case {i}: return value?.Name;" for i in range(26))
        cs = f"public static string? ResolveProcedure(int kind, Item? value)\n{{\n    switch (kind)\n    {{\n{cases}\n        default: return null;\n    }}\n}}\n"
        hits = spaghetti_guard.scan_file("opencw/Services/Resolve.cs", cs)
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
