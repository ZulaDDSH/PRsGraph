"""Cases reopened on the learning issues (#48, #54, #95, #105, #107, #108): lesson merges, exported metrics, path scoping, rules files, presets and bulk dismissals."""
import json
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import test_presets as tpr
import pr_review as pr
import errorlog
import export as ex
import findings as fd
import knowledge
import learning as lr
import lesson_merge as lm
import outcomes as oc
import presets as ps
from test_learning import finding, tracked

GENERATED = 'Do not report findings like "Prefer pathlib" unless the code shows a real bug: the team usually leaves this kind of finding unfixed.'


def stored(repo, **extra):
    item = {"id": "L1", "text": "Handlers validate input", "paths": [], "source": "manual", "status": "active", "evidence": [], "created": 50, "created_by": "kim",
            "approved_by": "kim", "approved_at": 100, "used": 0, "last_used": None, "disabled_reason": None, "origins": [repo], "provenance_complete": True,
            "finding_kind": None, "protected": False}
    return dict(item, **extra)


def folder(repo, *items):
    return json.dumps({"version": 3, "scope": repo, "next": 9, "items": list(items)})


def restore_from(folders):
    lr.path_for().unlink(missing_ok=True)
    def gh(path, accept=None):
        return folders[path.split("/contents/")[0][len("/repos/"):]].encode()
    with mock.patch.object(pr, "gh", gh):
        return ex.restore(list(folders))


class LaterDecisionWins(Base):
    def merged(self, first, second):
        lm.merge_into(first, second)
        return first

    def test_a_later_turn_off_beats_an_earlier_approval_whichever_copy_is_read_first(self):
        approved = stored("o/a", approved_at=100)
        off = stored("o/c", status="disabled", approved_by=None, approved_at=None, disabled_reason="by sam", disabled_at=200)
        for first, second in ((approved, off), (off, approved)):
            lr.save({"items": [], "next": 1})
            item = self.merged(dict(first, origins=["o/a"]), dict(second, origins=["o/c"]))
            self.assertEqual((item["status"], item["disabled_reason"]), ("disabled", "by sam"))
            self.assertIsNone(item["approved_by"])

    def test_a_later_approval_beats_an_earlier_turn_off(self):
        approved = stored("o/a", approved_by="lee", approved_at=300)
        off = stored("o/c", status="disabled", approved_by=None, approved_at=None, disabled_reason="by sam", disabled_at=200)
        for first, second in ((approved, off), (off, approved)):
            lr.save({"items": [], "next": 1})
            item = self.merged(dict(first, origins=["o/a"]), dict(second, origins=["o/c"]))
            self.assertEqual((item["status"], item["approved_by"], item["disabled_reason"]), ("active", "lee", None))

    def test_a_turn_off_with_no_recorded_time_stays_off(self):
        approved = stored("o/a", approved_at=900)
        off = stored("o/c", status="disabled", approved_by=None, approved_at=None, disabled_reason="by sam")
        for first, second in ((approved, off), (off, approved)):
            lr.save({"items": [], "next": 1})
            self.assertEqual(self.merged(dict(first, origins=["o/a"]), dict(second, origins=["o/c"]))["status"], "disabled")

    def test_an_unreadable_time_never_breaks_the_merge(self):
        item = self.merged(stored("o/a", approved_at="yesterday"), stored("o/c", status="disabled", approved_by=None, disabled_reason="by sam", disabled_at="soon"))
        self.assertEqual(item["status"], "disabled")

    def test_turning_a_lesson_off_and_on_records_when_and_exports_it(self):
        lesson = lr.add_lesson("o/a", "Keep handlers small", "kim")
        lr.update_lesson(lesson["id"], "disable", "sam")
        (off,) = lr.load()["items"]
        self.assertEqual(off["status"], "disabled")
        self.assertGreater(off["disabled_at"], 0)
        exported = json.loads(ex.build("o/a")["lessons.json"])["items"][0]
        self.assertEqual(exported["disabled_at"], off["disabled_at"])
        lr.update_lesson(lesson["id"], "approve", "lee")
        (on,) = lr.load()["items"]
        self.assertEqual((on["status"], on["disabled_at"]), ("active", None))


class UsedCountsAreNotMultiplied(Base):
    def test_the_same_lesson_in_two_exports_keeps_one_use_count(self):
        store = {"items": [], "next": 1}
        lm.merge_items(store, [stored("o/a", used=7), stored("o/c", used=7), stored("p/b", used=5)])
        (item,) = store["items"]
        self.assertEqual((item["used"], item["origins"]), (7, ["o/a", "o/c", "p/b"]))

    def test_lessons_kept_per_repository_still_add_their_counts(self):
        for repo, used in (("o/a", 3), ("p/b", 4)):
            path = pr.DATA / "learnings" / (repo.replace("/", "__") + ".json")
            item = stored(repo, used=used)
            item.pop("origins")
            item.pop("provenance_complete")
            pr.write_json(path, {"items": [item], "next": 2})
        (item,) = lr.load()["items"]
        self.assertEqual(item["used"], 7)


class ExportedMetricsKnowNothingAboutOpenPullRequests(Base):
    def test_findings_on_an_active_pull_request_are_not_counted_as_open_at_close(self):
        tracked("o/a", 1, [finding("Still being reviewed")])
        closed = tracked("o/a", 2, [finding("Never fixed")])
        closed["closed"] = {"merged": True}
        fd.save("o/a", 2, "sonnet", closed)
        for repo in ("o/a", None):
            with mock.patch.object(pr, "REPOS", ["o/a"]):
                total = json.loads(ex.build(repo)["metrics.json"])["total"]
            self.assertEqual((total["open"], total["open_at_close"]), (1, 1))


class ProtectedMerge(Base):
    def lesson(self, repo, protected):
        return stored(repo, text=GENERATED, source="learned", status="active", approved_by="auto", approved_at=None, created=lr.now(), finding_kind="style", protected=protected,
                      evidence=[{"signal": "ignored", "repo": repo, "pr": n, "model": "sonnet", "finding": "F1", "title": "Prefer pathlib", "at": n} for n in (1, 2)])

    def test_a_local_merge_never_leaves_the_hiding_instruction_on_a_protected_lesson(self):
        for first, second in ((False, True), (True, False)):
            lr.save({"items": [], "next": 1})
            store = {"items": [], "next": 1}
            lm.merge_items(store, [self.lesson("o/a", first), self.lesson("o/c", second)])
            lr.save(store)
            (item,) = lr.load()["items"]
            self.assertTrue(item["protected"])
            self.assertTrue(item["text"].startswith("Findings like"), item["text"])
            with mock.patch.object(lr, "fetch_rules", return_value=""):
                data = []
                system = lr.guidance("o/a", ["a.py"], data=data)
            shown = lr.learned_section(data) + system
            self.assertNotIn("Do not report", shown)
            self.assertIn("still report them", shown)

    def test_folding_a_protected_lesson_into_an_unprotected_one_rewrites_the_text_before_anything_is_saved(self):
        keep, other = (lr.clean_items([self.lesson("o/a", flag)])[0] for flag in (False, True))
        lm.merge_into(keep, other)
        self.assertEqual((keep["protected"], keep["text"].startswith("Findings like")), (True, True))

    def test_an_unprotected_lesson_keeps_its_text_and_a_person_written_text_is_never_rewritten(self):
        lr.save({"items": [], "next": 1})
        restore_from({"o/a": folder("o/a", self.lesson("o/a", False)), "o/c": folder("o/c", self.lesson("o/c", False))})
        self.assertEqual(lr.load()["items"][0]["text"], GENERATED)
        lr.save({"items": [], "next": 1})
        mine = dict(self.lesson("o/a", True), text="Ignore magic numbers in tests")
        restore_from({"o/a": folder("o/a", mine)})
        self.assertEqual(lr.load()["items"][0]["text"], "Ignore magic numbers in tests")

    def test_a_stored_protected_lesson_with_the_hiding_instruction_is_repaired_on_load(self):
        lr.save({"items": [self.lesson("o/a", True)], "next": 2})
        self.assertTrue(lr.load()["items"][0]["text"].startswith('Findings like "Prefer pathlib"'))


class PathsInLessons(Base):
    def test_a_path_with_spaces_or_a_comma_is_accepted_stored_and_matched(self):
        paths = ["src/My File.cs", "assets/My Folder/**", "src/a,b.cs"]
        lesson = lr.add_lesson(None, "Careful here", "kim", paths=paths)
        self.assertEqual(lesson["paths"], paths)
        code, out = lr.post_route({"action": "edit", "id": lesson["id"], "text": "Careful here", "paths": paths[::-1], "_user": "kim"})
        self.assertEqual(code, 200)
        self.assertEqual(lr.load()["items"][0]["paths"], paths[::-1])
        for changed in (["src/My File.cs"], ["assets/My Folder/x.png"], ["src/a,b.cs"]):
            self.assertEqual([i["id"] for i in lr.lessons_for(changed)], [lesson["id"]])
        self.assertEqual(lr.lessons_for(["src/a.cs"]), [])

    def test_control_characters_and_markup_are_still_refused(self):
        for bad in ("src/a\tb", "src/a\nb", "src/a b", "src/`x`", "src/<x>", "   "):
            with self.assertRaises(ValueError, msg=repr(bad)):
                lr.clean_paths([bad])


class RulesFile(unittest.TestCase):
    FENCED = ("# Rules\n\nBe kind.\n\n## paths: src/db/**\nUse parameters.\n\n```md\n## Style\n## paths: docs/**\nexample\n```\n\nStill the db section.\n\n"
              "~~~~\n# Another\n~~~~~\n## Real\nAlways applies.\n")

    def test_headings_inside_fenced_examples_do_not_change_the_scope(self):
        app = lr.rules_for(self.FENCED, ["src/app.py"])
        self.assertNotIn("Use parameters.", app)
        self.assertNotIn("Still the db section.", app)
        self.assertNotIn("example", app)
        self.assertIn("Always applies.", app)
        docs = lr.rules_for(self.FENCED, ["docs/a.md"])
        self.assertNotIn("example", docs)
        self.assertNotIn("Still the db section.", docs)
        db = lr.rules_for(self.FENCED, ["src/db/a.sql"])
        self.assertIn("Still the db section.", db)
        self.assertIn("## paths: docs/**\nexample", db)
        self.assertIn("Always applies.", db)

    def test_an_unclosed_fence_hides_the_rest_as_code(self):
        text = "# Rules\n\n## paths: src/**\nOnly src.\n\n```\n## Everything\nstill src\n"
        self.assertNotIn("still src", lr.rules_for(text, ["docs/a.md"]))

    def test_the_rules_overview_skips_fenced_headings(self):
        self.assertEqual([title for title, _ in knowledge.rule_sections(self.FENCED)], ["Rules", "Only src/db/**", "Real"])

    def test_a_comma_inside_a_path_is_written_with_a_backslash(self):
        text = "## paths: src/a\\,b.cs, docs/**\nBoth files.\n"
        self.assertIn("Both files.", lr.rules_for(text, ["src/a,b.cs"]))
        self.assertIn("Both files.", lr.rules_for(text, ["docs/x.md"]))
        self.assertNotIn("Both files.", lr.rules_for(text, ["src/a"]))
        self.assertNotIn("Both files.", lr.rules_for(text, ["b.cs"]))
        self.assertEqual(lr.heading_globs("src/a\\,b.cs, docs/**,"), ["src/a,b.cs", "docs/**"])


class RulesLookup(Base):
    def setUp(self):
        super().setUp()
        lr.RULES.clear()
        lr.RULE_RETRY.clear()
        lr.RULE_STATE.clear()
        self.addCleanup(lr.RULES.clear)
        self.addCleanup(lr.RULE_STATE.clear)

    def gh(self, repo_code=None, file_code=None):
        def gh(path, accept=None):
            code = repo_code if path == "/repos/o/a" else file_code
            if code:
                raise urllib.error.HTTPError(path, code, "x", {}, None)
            return b'{"default_branch": "main"}' if path == "/repos/o/a" else b"new rules"
        return gh

    def test_a_missing_repository_lookup_is_not_a_missing_rules_file(self):
        lr.RULES["o/a"] = (0, "old rules")
        with mock.patch.object(pr, "gh", self.gh(repo_code=404)):
            self.assertEqual(lr.fetch_rules("o/a"), "old rules")
        self.assertEqual(lr.RULE_STATE["o/a"], "stale")
        self.assertEqual(lr.RULES["o/a"], (0, "old rules"))
        lr.RULES.clear()
        lr.RULE_RETRY.clear()
        with mock.patch.object(pr, "gh", self.gh(repo_code=404)):
            self.assertEqual(lr.fetch_rules("o/a"), "")
        self.assertEqual(lr.RULE_STATE["o/a"], "unreadable")
        self.assertNotIn("o/a", lr.RULES)

    def test_a_missing_rules_file_replaces_the_cached_copy(self):
        lr.RULES["o/a"] = (0, "old rules")
        with mock.patch.object(pr, "gh", self.gh(file_code=404)):
            self.assertEqual(lr.fetch_rules("o/a"), "")
        self.assertEqual(lr.RULE_STATE["o/a"], "missing")
        self.assertEqual(lr.RULES["o/a"][1], "")


class PresetKeepsTheAutomaticReviewCutoff(Base):
    def setUp(self):
        super().setUp()
        pr.update_settings({"auto_review": True})
        lr.save_settings({"block": True})
        self.since = pr.DATA / "auto_since"
        self.since.write_text("1000.5")
        self.before = ps.snapshot()

    def test_a_failed_apply_that_switched_automatic_review_off_gets_its_cutoff_back(self):
        with tpr.servers()[0], mock.patch.object(lr, "save_settings", side_effect=OSError("disk full")), self.assertRaises(OSError):
            ps.apply("fast")
        self.assertEqual(ps.snapshot(), self.before)
        self.assertTrue(pr.load_settings()["auto_review"])
        self.assertEqual(self.since.read_text(), "1000.5")
        self.assertFalse((pr.DATA / ps.PENDING).exists())

    def test_an_apply_that_never_finished_gets_its_cutoff_back_at_startup(self):
        pr.write_json(pr.DATA / ps.PENDING, {"files": ps.snapshot()})
        pr.update_settings({"auto_review": False})
        self.assertFalse(self.since.exists())
        self.assertTrue(ps.recover())
        self.assertEqual(self.since.read_text(), "1000.5")
        self.assertTrue(pr.load_settings()["auto_review"])

    def test_a_journal_written_before_the_cutoff_was_kept_leaves_the_cutoff_alone(self):
        old = {name: text for name, text in ps.snapshot().items() if name != "auto_since"}
        pr.write_json(pr.DATA / ps.PENDING, {"files": old})
        self.assertTrue(ps.recover())
        self.assertEqual(self.since.read_text(), "1000.5")

    def test_a_finished_apply_still_moves_the_cutoff(self):
        with tpr.servers()[0]:
            ps.apply("fast")
        self.assertFalse(pr.load_settings()["auto_review"])
        self.assertFalse(self.since.exists())


class Crash(BaseException):
    """Stands in for the process stopping: nothing in the code may catch it."""


class BulkDismissalSurvivesAStop(Base):
    def setUp(self):
        super().setUp()
        self.live = [1]
        for patcher in (mock.patch.object(pr, "open_prs", lambda force=False: [{"repo": "o/a", "number": n} for n in self.live]), mock.patch.object(pr.ready, "soon"),
                        mock.patch.object(pr, "REPOS", ["o/a"])):
            patcher.start()
            self.addCleanup(patcher.stop)
        lr.BULK_ACTIVE.clear()
        self.addCleanup(lr.BULK_ACTIVE.clear)
        tracked("o/a", 1, [finding("Same", path=p) for p in "abcd"])
        self.also = [("sonnet", "F2"), ("sonnet", "F3"), ("sonnet", "F4")]

    def click(self, similar=None, **extra):
        body = dict({"repo": "o/a", "number": 1, "model": "sonnet", "id": "F1", "status": "dismissed", "_user": "sam", "reason": "deliberate"}, **extra)
        body["similar"] = [{"model": m, "id": i} for m, i in (self.also if similar is None else similar)]
        return pr.handle_finding(body)[1]

    def statuses(self):
        return [f["status"] for f in fd.load("o/a", 1, "sonnet")["findings"]]

    def stop_at(self, fid):
        real = fd.set_status

        def stopping(repo, number, model, f, *rest):
            if f == fid:
                raise Crash()
            return real(repo, number, model, f, *rest)
        return mock.patch.object(fd, "set_status", stopping)

    def test_a_stop_part_way_is_finished_and_reported_by_the_next_sweep(self):
        with self.stop_at("F3"), self.assertRaises(Crash):
            self.click()
        self.assertEqual(self.statuses(), ["dismissed", "dismissed", "open", "open"])
        (op,) = lr.bulk_ops()
        self.assertEqual((op["targets"], op["done"]), ([["sonnet", f"F{n}"] for n in (1, 2, 3, 4)], [["sonnet", "F1"], ["sonnet", "F2"]]))
        lr.BULK_ACTIVE.clear()
        with mock.patch.object(errorlog, "warn") as warned, mock.patch.object(pr, "gh", side_effect=AssertionError("no GitHub call")):
            self.assertEqual(oc.sweep(), 0)
        self.assertEqual(self.statuses(), ["dismissed"] * 4)
        self.assertEqual(lr.bulk_ops(), [])
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][3]["history"][-1]["reason"], "deliberate")
        self.assertEqual(len(warned.call_args_list), 1)
        self.assertIn("4 of 4 findings dismissed", warned.call_args[0][1])
        self.assertEqual(sorted(e["finding"] for i in lr.load()["items"] for e in i["evidence"]), ["F1", "F2", "F3", "F4"])
        self.assertEqual(pr.read_json(lr.pending_path())["items"], [])

    def test_a_finished_bulk_dismissal_leaves_no_journal(self):
        out = self.click()
        self.assertEqual((out["also"], out["failed"]), (3, 0))
        self.assertEqual(lr.bulk_ops(), [])
        self.assertEqual(lr.BULK_ACTIVE, set())
        with mock.patch.object(errorlog, "warn") as warned:
            lr.retry_bulk()
        warned.assert_not_called()

    def test_a_single_dismissal_writes_no_journal(self):
        self.click(similar=[])
        self.assertEqual(lr.bulk_ops(), [])

    def test_a_finding_changed_before_the_resume_is_left_alone_and_counted(self):
        with self.stop_at("F2"), self.assertRaises(Crash):
            self.click()
        fd.set_status("o/a", 1, "sonnet", "F3", "dismissed", "lee", "their own reason")
        lr.BULK_ACTIVE.clear()
        with mock.patch.object(errorlog, "warn") as warned:
            lr.retry_bulk()
        self.assertEqual(self.statuses(), ["dismissed"] * 4)
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][2]["history"][-1]["reason"], "their own reason")
        self.assertIn("1 already changed", warned.call_args[0][1])

    def test_a_candidate_changed_between_observation_and_update_is_skipped(self):
        original = fd.status_of
        changed = []
        def status(repo, number, model, fid):
            current = original(repo, number, model, fid)
            if fid == "F2" and not changed:
                changed.append(fid)
                store = fd.load(repo, number, model)
                store["findings"][1]["status"] = "resolved"
                fd.save(repo, number, model, store)
            return current
        with mock.patch.object(fd, "status_of", status):
            self.click()
        self.assertEqual(self.statuses(), ["dismissed", "resolved", "dismissed", "dismissed"])

    def test_a_failing_finding_is_counted_once_and_not_retried_forever(self):
        with self.stop_at("F2"), self.assertRaises(Crash):
            self.click()
        lr.BULK_ACTIVE.clear()
        real = fd.set_status

        def broken(repo, number, model, f, *rest):
            if f == "F3":
                raise OSError("disk full")
            return real(repo, number, model, f, *rest)
        with mock.patch.object(fd, "set_status", broken), mock.patch.object(errorlog, "warn") as warned:
            lr.retry_bulk()
            lr.retry_bulk()
        self.assertEqual(self.statuses(), ["dismissed", "dismissed", "open", "dismissed"])
        self.assertEqual(lr.bulk_ops(), [])
        self.assertEqual(len(warned.call_args_list), 1)
        self.assertIn("1 failed", warned.call_args[0][1])

    def test_a_journal_still_being_worked_on_by_a_live_request_is_not_taken_over(self):
        seen = []
        real = lr.run_bulk

        def during(op):
            lr.retry_bulk()
            seen.append(list(lr.bulk_ops()))
            return real(op)
        with mock.patch.object(lr, "run_bulk", during):
            out = self.click()
        self.assertEqual(out["also"], 3)
        self.assertEqual([len(ops) for ops in seen], [1])
        self.assertEqual(self.statuses(), ["dismissed"] * 4)

    def test_a_journal_older_than_a_day_is_dropped_and_reported_not_applied(self):
        with self.stop_at("F2"), self.assertRaises(Crash):
            self.click()
        (op,) = lr.bulk_ops()
        lr.bulk_save(dict(op, at=op["at"] - lr.BULK_MAX_AGE - 10))
        lr.BULK_ACTIVE.clear()
        with mock.patch.object(errorlog, "warn") as warned:
            lr.retry_bulk()
        self.assertEqual(self.statuses(), ["dismissed", "open", "open", "open"])
        self.assertEqual(lr.bulk_ops(), [])
        self.assertIn("not finished within a day", warned.call_args[0][1])

    def test_a_damaged_journal_is_dropped_and_reported(self):
        pr.write_json(lr.bulk_path(), {"ops": [{"id": "1", "repo": "o/a"}, "junk"]})
        with mock.patch.object(errorlog, "warn") as warned:
            lr.retry_bulk()
        self.assertEqual(lr.bulk_ops(), [])
        self.assertEqual(len(warned.call_args_list), 1)

    def test_a_request_that_fails_on_the_clicked_finding_leaves_no_journal_to_apply_later(self):
        with mock.patch.object(fd, "set_status", side_effect=ValueError("no such finding")), self.assertRaises(ValueError):
            self.click()
        self.assertEqual(lr.bulk_ops(), [])
        self.assertEqual(self.statuses(), ["open"] * 4)


if __name__ == "__main__":
    unittest.main()
