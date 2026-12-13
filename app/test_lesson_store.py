import json
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import export as ex
import learning as lr
import lesson_merge as lm
import lesson_identity


def learned(n, kind="style", status="candidate", paths=(), text=None, created=None, evidence=()):
    return {"id": f"L{n}", "text": text or f"lesson {n}", "paths": list(paths), "source": "learned", "status": status, "evidence": list(evidence),
            "created": created if created is not None else lr.now() - 1000 + n, "created_by": "auto", "approved_by": "auto" if status == "active" else None, "used": 0,
            "last_used": None, "disabled_reason": None, "origins": ["o/a"], "provenance_complete": True, "finding_kind": kind}


def passed(n, title="Magic number", signal="ignored", repo="o/a", finding="F1"):
    return {"signal": signal, "repo": repo, "pr": n, "model": "sonnet", "finding": finding, "title": title, "path": "a.py", "user": "", "reason": "", "at": n}


def fill(count, **first):
    store = {"items": [learned(n) for n in range(1, count + 1)], "next": count + 1}
    store["items"][0].update(first)
    lr.PR.write_json(lr.path_for(), store)


class Capacity(Base):
    def test_a_new_candidate_never_pushes_out_an_old_manual_active_lesson(self):
        fill(lr.MAX_LESSONS, source="manual", status="active", text="Standing guidance", approved_by="sam")
        lr.record_signal("o/a", 9, "sonnet", {"id": "F1", "title": "Brand new kind of finding", "kind": "docs", "path": "d.md"}, "ignored")
        items = lr.load()["items"]
        self.assertEqual(len(items), lr.MAX_LESSONS)
        self.assertIn("Standing guidance", [i["text"] for i in items])
        self.assertTrue(any("Brand new kind" in i["text"] for i in items))
        self.assertEqual(lr.archived(), 1)
        archived = json.loads((lr.path_for().parent / lr.ARCHIVE_NAME).read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((archived["reason"], archived["item"]["id"]), ("capacity", "L2"))

    def test_nothing_in_use_is_ever_evicted_and_a_person_is_told_when_the_store_is_full(self):
        store = {"items": [dict(learned(n), status="active") for n in range(1, lr.MAX_LESSONS + 1)], "next": lr.MAX_LESSONS + 1}
        lr.PR.write_json(lr.path_for(), store)
        with self.assertRaises(ValueError):
            lr.add_lesson(None, "One more", "sam")
        self.assertEqual(len(lr.load()["items"]), lr.MAX_LESSONS)
        self.assertEqual(lr.archived(), 0)

    def test_an_oversized_restore_archives_the_overflow_instead_of_dropping_it(self):
        items = [learned(n) for n in range(1, lr.MAX_LESSONS + 51)]
        items[0].update(source="manual", status="active", text="Oldest standing rule")
        data = json.dumps({"version": 3, "scope": "o/a", "next": 500, "items": items})
        with mock.patch.object(pr, "gh", return_value=data.encode()):
            self.assertEqual(ex.restore(["o/a"]), lr.MAX_LESSONS + 50)
        self.assertEqual(len(lr.load()["items"]), lr.MAX_LESSONS)
        self.assertEqual(lr.archived(), 50)
        self.assertIn("Oldest standing rule", [i["text"] for i in lr.load()["items"]])

    def test_restore_retry_after_store_write_failure_does_not_archive_twice(self):
        items = [learned(1, created=1), learned(2, created=2)]
        data = json.dumps({"version": 3, "scope": "o/a", "items": items})
        write = pr.write_json

        def failed(path, value):
            if path == lr.path_for():
                raise OSError("store replacement failed")
            return write(path, value)

        with mock.patch.object(lr, "MAX_LESSONS", 1), mock.patch.object(pr, "gh", return_value=data.encode()):
            with mock.patch.object(pr, "write_json", side_effect=failed):
                with self.assertRaises(OSError):
                    ex.restore(["o/a"])
            archive = lr.path_for().parent / lr.ARCHIVE_NAME
            before = archive.read_bytes()
            self.assertEqual(lr.archived(), 1)
            self.assertFalse(lr.path_for().exists())
            self.assertEqual(pr.read_json(ex.restore_marker())["pending"], ["o/a"])
            ex.restore(["o/a"])
        self.assertEqual(archive.read_bytes(), before)
        self.assertEqual([item["id"] for item in lr.load()["items"]], ["L2"])
        self.assertFalse(ex.restore_marker().exists())

    def test_archive_retains_distinct_snapshots_of_the_same_lesson(self):
        with mock.patch.object(lr, "MAX_LESSONS", 1):
            for text in ("Original guidance", "Updated guidance"):
                lr.save({"items": [learned(1, text=text, created=1), learned(2, created=2)], "next": 3})
        archive = lr.path_for().parent / lr.ARCHIVE_NAME
        entries = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([entry["item"]["text"] for entry in entries], ["Original guidance", "Updated guidance"])
        self.assertTrue(all(entry["reason"] == "capacity" for entry in entries))

    def test_capacity_save_preserves_damaged_archive_lines_and_appends_clean_record(self):
        first, second, keep = [learned(n, created=n) for n in (1, 2, 3)]
        lesson_identity.ensure(first)
        archive = lr.path_for().parent / lr.ARCHIVE_NAME
        archive.parent.mkdir(parents=True, exist_ok=True)
        original = (json.dumps({"at": 7, "reason": "capacity", "item": first}) + "\nnull\n[]\n").encode() + b'\xff{"unfinished":'
        archive.write_bytes(original)
        with mock.patch.object(lr, "MAX_LESSONS", 1):
            lr.save({"items": [first, second, keep], "next": 4})
        updated = archive.read_bytes()
        self.assertTrue(updated.startswith(original + b"\n"))
        appended = updated[len(original) + 1:].decode().splitlines()
        self.assertEqual(len(appended), 1)
        self.assertEqual(json.loads(appended[0])["item"], second)
        self.assertEqual([item["id"] for item in lr.load()["items"]], ["L3"])


class EvidenceWindow(Base):
    def test_duplicate_signals_from_one_pull_request_cannot_crowd_out_other_pull_requests(self):
        item = learned(1, evidence=[passed(1, signal="fixed"), passed(2, signal="ignored"), passed(3, signal="dismissal")])
        item["evidence"] += [passed(4, finding=f"F{n}") for n in range(lr.EVIDENCE_MAX + 5)]
        item["evidence"] = lr.trim_evidence(item["evidence"])
        self.assertEqual(len(item["evidence"]), lr.EVIDENCE_MAX)
        self.assertEqual((lr.votes(item), lr.fix_rate(item)), (3, 0.25))
        self.assertEqual(len(lr.prs_with(item, ("fixed",))), 1)

    def test_more_signals_than_the_limit_keep_the_counts_of_every_pull_request(self):
        for n in range(1, 31):
            lr.record_signal("o/a", n, "sonnet", {"id": "F1", "title": "Magic number", "kind": "style", "path": "a.py"}, "ignored" if n > 1 else "fixed")
            for k in range(2, 6):
                lr.record_signal("o/a", n, "sonnet", {"id": f"F{k}", "title": "Magic number", "kind": "style", "path": "a.py"}, "ignored")
        item = lr.load()["items"][0]
        self.assertEqual(len(item["evidence"]), lr.EVIDENCE_MAX)
        self.assertEqual(len({lr.pr_key(e) for e in item["evidence"]}), lr.EVIDENCE_MAX)
        self.assertEqual(lr.votes(item), lr.EVIDENCE_MAX)

    def test_the_old_fixed_outcome_survives_later_duplicate_signals(self):
        lr.record_signal("o/a", 1, "sonnet", {"id": "F1", "title": "Magic number", "kind": "style", "path": "a.py"}, "ignored")
        lr.record_signal("o/a", 2, "sonnet", {"id": "F1", "title": "Magic number", "kind": "style", "path": "a.py"}, "fixed")
        for k in range(1, 40):
            lr.record_signal("o/a", 3, "sonnet", {"id": f"F{k}", "title": "Magic number", "kind": "style", "path": "a.py"}, "ignored")
        item = lr.load()["items"][0]
        self.assertEqual(len(lr.prs_with(item, ("fixed",))), 1)
        self.assertEqual(lr.fix_rate(item), round(1 / 3, 3))


class PromptBudget(Base):
    def seed(self, *items):
        lr.PR.write_json(lr.path_for(), {"items": list(items), "next": 100})

    def test_a_person_written_lesson_is_not_crowded_out_by_voted_learned_ones(self):
        long = lambda n: learned(n, status="active", text="x" * 900, evidence=[passed(k, finding=f"F{n}") for k in range(1, 5)])
        manual = dict(learned(50, status="active", text="Always run the linter"), source="manual", approved_by="sam")
        self.seed(*[long(n) for n in range(1, 12)], manual)
        left = []
        picked = lr.lessons_for(["a.py"], omitted=left)
        self.assertEqual(picked[0]["text"], "Always run the linter")
        self.assertEqual(len(picked), lr.MAX_PROMPT_LESSONS)
        self.assertEqual(len(picked) + len(left), 12)
        self.assertEqual(len(left), 12 - len(picked))
        self.assertGreater(len(left), 0)

    def test_a_lesson_too_long_for_what_is_left_does_not_exclude_shorter_ones(self):
        votes = lambda n: [passed(k, finding=f"F{n}") for k in range(1, n + 3)]
        big = learned(1, status="active", text="b" * 3000, evidence=votes(5))
        huge = learned(2, status="active", text="h" * 3000, evidence=votes(4))
        small = learned(3, status="active", text="small", evidence=votes(1))
        self.seed(big, huge, small)
        left = []
        with mock.patch.object(lr, "LESSONS_MAX_CHARS", 400):
            picked = lr.lessons_for(["a.py"], omitted=left)
        self.assertEqual([i["id"] for i in picked], ["L1", "L3"])
        self.assertEqual([i["id"] for i in left], ["L2"])

    def test_a_lesson_left_out_for_space_does_not_expire_as_unused(self):
        start = lr.now()
        keep = [learned(n, status="active", text="k" * 900, evidence=[passed(1)] * 3) for n in range(1, 5)]
        self.seed(*keep, learned(9, status="active", text="s" * 900))
        for days in (0, 80, 160):
            left = []
            with mock.patch.object(lr, "LESSONS_MAX_CHARS", 1100):
                lr.lessons_for(["a.py"], at=start + days * 86400, omitted=left)
            self.assertEqual([i["id"] for i in left], ["L9"])
        self.assertEqual({i["id"]: i["status"] for i in lr.load()["items"]}["L9"], "active")

    def test_the_guidance_notes_say_when_lessons_were_left_out(self):
        self.seed(*[learned(n, status="active", paths=["a.py"], text="x" * 900, evidence=[passed(k, finding=f"F{n}") for k in range(1, 5)]) for n in range(1, 12)])
        notes = []
        with mock.patch.object(lr, "fetch_rules", lambda repo: ""):
            lr.guidance("o/a", ["a.py"], notes)
        self.assertTrue(any("3 applicable lessons did not fit" in n for n in notes))

    def test_the_guidance_notes_stay_quiet_about_unscoped_learned_lessons_left_out(self):
        self.seed(*[learned(n, status="active", text="x" * 900, evidence=[passed(k, finding=f"F{n}") for k in range(1, 5)]) for n in range(1, 12)])
        notes = []
        with mock.patch.object(lr, "fetch_rules", lambda repo: ""):
            lr.guidance("o/a", ["a.py"], notes)
        self.assertFalse(any("did not fit" in n for n in notes))


class RulesFile(Base):
    def gh(self, text=None, fail=None):
        def gh(path, accept=None):
            if path == "/repos/o/a":
                return b'{"default_branch": "main"}'
            if fail:
                raise fail
            return text.encode()
        return gh

    def setUp(self):
        super().setUp()
        lr.RULES.clear()
        lr.RULE_RETRY.clear()
        lr.RULE_STATE.clear()
        self.addCleanup(lr.RULES.clear)
        self.addCleanup(lr.RULE_STATE.clear)

    def test_a_section_after_the_old_character_limit_still_reaches_the_reviewer(self):
        text = "# Rules\nShort general rule.\n\n## paths: other/**\n" + ("Filler line for other files.\n" * 400) + "\n## paths: late/**\nUse the late-section helper.\n"
        self.assertGreater(text.index("late-section"), lr.RULES_MAX)
        with mock.patch.object(pr, "gh", self.gh(text)):
            notes = []
            guide = lr.guidance("o/a", ["late/x.py"], notes)
        self.assertIn("late-section helper", guide)
        self.assertEqual(lr.RULE_STATE["o/a"], "ok")

    def test_rules_longer_than_the_prompt_limit_are_reported_as_cut(self):
        text = "# Rules\n" + "Every line applies to every file.\n" * 400
        with mock.patch.object(pr, "gh", self.gh(text)):
            notes = []
            guide = lr.guidance("o/a", ["x.py"], notes)
        self.assertLessEqual(len(guide), lr.RULES_MAX + 400)
        self.assertTrue(any("longer than" in n for n in notes))

    def test_a_first_read_failure_is_reported_and_a_stale_copy_is_flagged(self):
        with mock.patch.object(pr, "gh", self.gh(fail=urllib.error.URLError("down"))):
            notes = []
            self.assertEqual(lr.guidance("o/a", ["x.py"], notes), "")
        self.assertEqual(lr.RULE_STATE["o/a"], "unreadable")
        self.assertTrue(any("could not be read" in n for n in notes))
        lr.RULES["o/a"] = (0, "Old rule.")
        lr.RULE_RETRY["o/a"] = 0
        with mock.patch.object(pr, "gh", self.gh(fail=urllib.error.URLError("down"))):
            notes = []
            self.assertIn("Old rule.", lr.guidance("o/a", ["x.py"], notes))
        self.assertTrue(any("earlier copy" in n for n in notes))

    def test_failed_rules_reads_are_coalesced_and_retry_after_cooldown(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        calls, result = [], []
        def failing(path, accept=None):
            calls.append(path)
            entered.set()
            release.wait(10)
            raise urllib.error.URLError("offline")
        with mock.patch.object(pr, "gh", failing):
            first = threading.Thread(target=lambda: result.append(lr.fetch_rules("o/a")))
            second = threading.Thread(target=lambda: result.append(lr.fetch_rules("o/a")))
            first.start()
            self.assertTrue(entered.wait(10))
            second.start()
            release.set()
            first.join(10)
            second.join(10)
            self.assertEqual(result, ["", ""])
            self.assertEqual(len(calls), 1)
            self.assertEqual(lr.fetch_rules("o/a"), "")
            self.assertEqual(len(calls), 1)
        lr.RULE_RETRY["o/a"] = 0
        with mock.patch.object(pr, "gh", self.gh("New rule.")):
            self.assertEqual(lr.fetch_rules("o/a"), "New rule.")
        self.assertEqual(lr.RULE_STATE["o/a"], "ok")

    def test_a_missing_file_is_not_a_problem(self):
        with mock.patch.object(pr, "gh", self.gh(fail=urllib.error.HTTPError("u", 404, "nf", {}, None))):
            notes = []
            lr.guidance("o/a", ["x.py"], notes)
        self.assertEqual((lr.RULE_STATE["o/a"], notes), ("missing", []))


class Migration(Base):
    def legacy(self, repo, text, used=0):
        item = learned(1, text=text, status="active")
        item.update(used=used, source="manual", finding_kind=None)
        path = lr.PR.DATA / "learnings" / (repo.replace("/", "__") + ".json")
        lr.PR.write_json(path, {"items": [item], "next": 2})
        return path

    def test_an_unreadable_legacy_file_is_left_for_a_retry_and_the_rest_still_merge(self):
        good, bad = self.legacy("o/a", "Good lesson", used=2), self.legacy("o/b", "Bad file")
        bad.write_text("{not json", encoding="utf-8")
        self.assertEqual(lm.migrate(), ["o/a"])
        self.assertTrue(bad.exists())
        self.assertTrue(good.with_name(good.name + ".migrated").exists())
        self.assertEqual([i["text"] for i in lr.load()["items"]], ["Good lesson"])
        bad.write_text(json.dumps({"items": [dict(learned(1, text="Fixed file", status="active"), source="manual")], "next": 2}), encoding="utf-8")
        self.assertEqual(lm.migrate(), ["o/b"])
        self.assertEqual(sorted(i["text"] for i in lr.load()["items"]), ["Fixed file", "Good lesson"])
        self.assertEqual(lm.legacy_files(), [])

    def test_an_unreadable_destination_is_never_replaced(self):
        old = self.legacy("o/a", "Legacy lesson")
        lr.path_for().write_text("{broken", encoding="utf-8")
        self.assertEqual(lm.migrate(), [])
        self.assertTrue(old.exists())
        self.assertEqual(lr.path_for().read_text(encoding="utf-8"), "{broken")

    def test_a_stop_between_saving_and_renaming_never_adds_use_counts_twice(self):
        self.legacy("o/a", "Counted once", used=3)
        real = Path.replace

        def stop_at_rename(path, target):
            if str(target).endswith(".migrated"):
                raise OSError("stopped")
            return real(path, target)
        with mock.patch.object(Path, "replace", stop_at_rename):
            with self.assertRaises(OSError):
                lm.migrate()
        saved = json.loads(lr.path_for().read_text(encoding="utf-8"))
        self.assertEqual([(i["text"], i["used"]) for i in saved["items"]], [("Counted once", 3)])
        self.assertEqual(len(saved["migrated"]), 1)
        self.assertEqual(len(lm.legacy_files()), 1)
        items = lr.load()["items"]
        self.assertEqual([(i["text"], i["used"]) for i in items], [("Counted once", 3)])
        self.assertEqual(lm.legacy_files(), [])
        self.assertNotIn("migrated", json.loads(lr.path_for().read_text(encoding="utf-8")))


class PartialRestore(Base):
    def folder(self, repo, *lessons):
        items = [dict(learned(n + 1, text=t), origins=[repo]) for n, t in enumerate(lessons)]
        return json.dumps({"version": 3, "scope": repo, "next": 50, "items": items}).encode()

    def test_a_repository_that_failed_is_read_again_without_duplicating_the_others(self):
        calls = []
        fail = {"o/a": True}

        def gh(path, accept=None):
            repo = path.split("/contents/")[0][len("/repos/"):]
            calls.append(repo)
            if fail.get(repo):
                raise urllib.error.URLError("transient")
            return self.folder(repo, f"Lesson from {repo}")
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "REPOS", ["o/a", "o/b"]):
            self.assertEqual(ex.restore(), 1)
            self.assertEqual([i["text"] for i in lr.load()["items"]], ["Lesson from o/b"])
            self.assertEqual(pr.read_json(ex.restore_marker())["pending"], ["o/a"])
            self.assertEqual(ex.restore(), 0)
            fail["o/a"] = False
            calls.clear()
            ex.retry_restore()
            self.assertEqual(calls, ["o/a"])
            self.assertEqual(sorted(i["text"] for i in lr.load()["items"]), ["Lesson from o/a", "Lesson from o/b"])
            self.assertIsNone(pr.read_json(ex.restore_marker()))
            ex.retry_restore()
            self.assertEqual(calls, ["o/a"])

    def test_a_repository_with_no_file_counts_as_restored(self):
        def gh(path, accept=None):
            raise urllib.error.HTTPError(path, 404, "nf", {}, None)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "REPOS", ["o/a"]):
            self.assertEqual(ex.restore(), 0)
        self.assertIsNone(pr.read_json(ex.restore_marker()))


if __name__ == "__main__":
    unittest.main()
