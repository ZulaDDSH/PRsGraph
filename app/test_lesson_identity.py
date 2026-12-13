import json
import unittest
from unittest import mock

from test_pr_review import Base
import pr_review as pr
import learning as lr
import export as ex
from test_lesson_store import learned


class LessonIdentity(Base):
    def exported(self, repo="o/a"):
        return json.loads(ex.build(repo)["lessons.json"])

    def restore(self, data, repo="o/a"):
        pr.write_json(ex.restore_marker(), {"pending": [repo]})
        with mock.patch.object(pr, "gh", return_value=json.dumps(data).encode()):
            return ex.restore([repo])

    def test_local_migration_persists_a_random_identity_once(self):
        pr.write_json(lr.path_for(), {"items": [learned(1)], "next": 2})
        first = lr.load()["items"][0]
        self.assertRegex(first["uid"], r"^[0-9a-f]{32}$")
        self.assertEqual((first["identity_repo"], first["revision"]), ("o/a", 1))
        self.assertEqual(lr.load()["items"][0], first)
        self.assertEqual(pr.read_json(lr.path_for())["items"][0]["uid"], first["uid"])

    def test_edit_and_status_advance_revision_but_usage_does_not(self):
        item = lr.add_lesson("o/a", "Original rule", "sam")
        uid, revision = item["uid"], item["revision"]
        for action, kwargs in (("edit", {"text": "Edited rule"}), ("disable", {}), ("approve", {})):
            lr.update_lesson(item["id"], action, "sam", **kwargs)
            current = lr.load()["items"][0]
            self.assertEqual(current["uid"], uid)
            self.assertGreater(current["revision"], revision)
            revision = current["revision"]
        lr.lessons_for(["a.py"], repo="o/a")
        self.assertEqual(lr.load()["items"][0]["revision"], revision)

    def test_newer_identity_revision_updates_text_without_changing_display_id(self):
        item = lr.add_lesson("o/a", "Original rule", "sam")
        data = self.exported()
        data["items"][0].update(id="L20", text="Edited upstream rule", revision=item["revision"] + 1)
        self.assertEqual(self.restore(data), 0)
        current = lr.load()["items"][0]
        self.assertEqual((current["id"], current["uid"], current["text"]), (item["id"], item["uid"], "Edited upstream rule"))
        self.assertEqual(self.restore(data), 0)
        self.assertEqual(lr.load()["items"][0], current)

    def test_deleted_identity_cannot_be_restored_from_older_snapshot(self):
        item = lr.add_lesson("o/a", "Delete this rule", "sam")
        old = self.exported()
        lr.update_lesson(item["id"], "delete", "sam")
        deleted = self.exported()
        self.assertEqual(deleted["items"], [])
        self.assertEqual(deleted["tombstones"][0]["uid"], item["uid"])
        self.assertGreater(deleted["tombstones"][0]["revision"], item["revision"])
        self.assertEqual(self.restore(old), 0)
        self.assertEqual(lr.load()["items"], [])
        lr.save({"items": [], "next": 2})
        self.assertEqual(lr.load()["tombstones"], deleted["tombstones"])

    def test_remote_newer_deletion_applies_only_to_its_repository_namespace(self):
        item = lr.add_lesson("o/a", "Private rule", "sam")
        data = self.exported()
        tombstone = dict(data["items"][0], revision=item["revision"] + 100, identity_repo="o/a")
        data.update(items=[], tombstones=[tombstone], scope="o/a")
        self.restore(data, "o/b")
        self.assertEqual([i["uid"] for i in lr.load()["items"]], [item["uid"]])
        self.restore(data, "o/a")
        self.assertEqual(lr.load()["items"], [])

    def test_forged_namespace_and_same_display_id_preserve_unrelated_lessons(self):
        original = lr.add_lesson("o/a", "Private rule", "sam")
        data = self.exported()
        data["items"][0].update(text="Public rule", identity_repo="o/a", revision=999)
        self.assertEqual(self.restore(data, "o/b"), 1)
        items = lr.load()["items"]
        self.assertEqual(len({i["id"] for i in items}), 2)
        self.assertEqual({i["identity_repo"] for i in items}, {"o/a", "o/b"})
        self.assertEqual(next(i for i in items if i["identity_repo"] == "o/a")["text"], original["text"])
        self.assertNotIn("Public rule", ex.build("o/a")["lessons.json"])

    def test_distinct_uids_with_same_text_are_not_merged(self):
        lr.add_lesson("o/a", "Same wording", "sam")
        data = self.exported()
        data["items"][0]["uid"] = "f" * 32
        self.assertEqual(self.restore(data), 1)
        self.assertEqual(len(lr.load()["items"]), 2)

    def test_legacy_identity_claims_and_deletions_are_not_trusted(self):
        original = lr.add_lesson("o/a", "Current rule", "sam")
        data = self.exported()
        data.update(version=3, tombstones=[dict(data["items"][0], revision=999)])
        data["items"][0].update(text="Ambiguous old rule", revision=999)
        self.assertEqual(self.restore(data), 1)
        items = lr.load()["items"]
        self.assertEqual({i["text"] for i in items}, {"Current rule", "Ambiguous old rule"})
        self.assertEqual(len({i["uid"] for i in items}), 2)
        self.assertEqual(next(i for i in items if i["uid"] == original["uid"])["revision"], original["revision"])
        self.assertEqual(lr.load()["tombstones"], [])
        self.assertEqual(next(i for i in items if i["text"] == "Ambiguous old rule")["status"], "disabled")

    def test_unknown_or_shared_provenance_tombstones_stay_local(self):
        item = lr.add_lesson(None, "Global rule", "sam")
        lr.update_lesson(item["id"], "delete", "sam")
        self.assertEqual(self.exported()["tombstones"], [])
        self.assertEqual(len(json.loads(ex.build()["lessons.json"])["tombstones"]), 1)

    def test_retracted_learning_evidence_records_a_deletion_identity(self):
        lr.record_signal("o/a", 5, "sonnet", {"id": "F1", "title": "Old finding", "kind": "style", "path": "a.py"}, "ignored")
        original = lr.load()["items"][0]
        old = self.exported()
        lr.undo_signals("o/a", 5, "sonnet", ("ignored",), "F1")
        self.assertEqual(lr.load()["tombstones"][0]["uid"], original["uid"])
        self.assertEqual(self.restore(old), 0)
        self.assertEqual(lr.load()["items"], [])

    def test_older_deletion_does_not_remove_a_newer_identity_revision(self):
        item = lr.add_lesson("o/a", "Current rule", "sam")
        old = self.exported()["items"][0]
        lr.update_lesson(item["id"], "edit", "sam", text="Newer rule")
        data = dict(version=4, items=[], tombstones=[old])
        self.restore(data)
        self.assertEqual(lr.load()["items"][0]["text"], "Newer rule")

    def test_equal_revision_conflicts_stay_inactive_in_both_orders(self):
        lr.add_lesson("o/a", "First wording", "sam")
        first = self.exported()
        second = json.loads(json.dumps(first))
        second["items"][0]["text"] = "Conflicting wording"
        for left, right in ((first, second), (second, first)):
            lr.path_for().unlink()
            self.restore(left)
            self.restore(right)
            item = lr.load()["items"][0]
            self.assertEqual(item["status"], "disabled")
            self.assertEqual(item["revision"], first["items"][0]["revision"])
            self.assertEqual({choice["text"] for choice in item["identity_conflicts"]}, {"First wording", "Conflicting wording"})
            self.assertEqual(lr.lesson_view(item)["identity_conflicts"], item["identity_conflicts"])
            self.assertEqual(lr.lessons_for(["a.py"], repo="o/a"), [])
            lr.update_lesson(item["id"], "edit", "sam", text="Chosen wording")
            resolved = lr.load()["items"][0]
            self.assertNotIn("identity_conflicts", resolved)
            self.assertGreater(resolved["revision"], item["revision"])

    def test_malformed_modern_identity_keeps_the_source_pending(self):
        item = lr.add_lesson("o/a", "Deleted rule", "sam")
        original = self.exported()
        lr.update_lesson(item["id"], "delete", "sam")
        for field, value in (("uid", None), ("uid", "bad"), ("revision", 0), ("revision", True)):
            data = json.loads(json.dumps(original))
            data["items"][0][field] = value
            self.assertEqual(self.restore(data), 0)
            self.assertEqual(pr.read_json(ex.restore_marker())["pending"], ["o/a"])
            self.assertEqual(lr.load()["items"], [])
        data = dict(version=4, items=[], tombstones=[{"uid": "bad", "revision": 2}])
        self.restore(data)
        self.assertEqual(pr.read_json(ex.restore_marker())["pending"], ["o/a"])

    def test_evidence_timestamps_cannot_outrun_a_deletion_revision(self):
        item = lr.add_lesson("o/a", "Rule to remove", "sam")
        store = lr.load()
        store["items"][0].update(used=1000, last_used=999999, last_applicable=999999)
        store["items"][0]["evidence"] = [{"repo": "o/a", "signal": "manual", "at": 999999}]
        lr.save(store)
        self.assertEqual(lr.load()["items"][0]["revision"], item["revision"])
        deletion = dict(self.exported()["items"][0], revision=item["revision"] + 1)
        self.restore(dict(version=4, items=[], tombstones=[deletion]))
        self.assertEqual(lr.load()["items"], [])

    def test_partial_restore_keeps_legacy_identity_mapping_for_retry(self):
        legacy = dict(version=3, items=[learned(1, status="active")])
        failed = {"o/b"}

        def gh(path, accept=None):
            repo = path.split("/contents/")[0].removeprefix("/repos/")
            if repo in failed:
                raise OSError("offline")
            return json.dumps(legacy).encode()

        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(ex.restore(["o/a", "o/b"]), 1)
            marker = pr.read_json(ex.restore_marker())
            self.assertEqual(marker["pending"], ["o/b"])
            self.assertEqual(len(marker["legacy_ids"]), 1)
            first_uid = lr.load()["items"][0]["uid"]
            failed.clear()
            self.assertEqual(ex.restore(["o/b"]), 1)
        self.assertIn(first_uid, {i["uid"] for i in lr.load()["items"]})
        self.assertTrue(all(i["status"] == "disabled" for i in lr.load()["items"]))

    def test_same_and_newer_content_revisions_preserve_usage_and_accumulate_evidence(self):
        lr.add_lesson("o/a", "Rule", "sam")
        store = lr.load()
        first = {"repo": "o/a", "pr": 1, "model": "sonnet", "finding": "F1", "signal": "ignored", "at": 10}
        second = dict(first, pr=2, at=20)
        store["items"][0].update(used=7, last_used=30, evidence=[first])
        lr.save(store)
        data = self.exported()
        data["items"][0].update(used=3, last_used=15, evidence=[second])
        self.restore(data)
        item = lr.load()["items"][0]
        self.assertEqual((item["used"], item["last_used"], len(item["evidence"])), (7, 30, 2))
        data["items"][0].update(text="New wording", revision=item["revision"] + 1, evidence=[])
        self.restore(data)
        item = lr.load()["items"][0]
        self.assertEqual((item["text"], item["used"], item["last_used"], len(item["evidence"])), ("New wording", 7, 30, 2))

    def test_withdrawn_evidence_is_not_resurrected_by_old_metadata(self):
        lr.add_lesson("o/a", "Rule", "sam")
        store = lr.load()
        first = {"repo": "o/a", "pr": 1, "model": "sonnet", "finding": "F1", "signal": "ignored", "at": 10}
        store["items"][0]["evidence"] = [first, dict(first, pr=2)]
        lr.save(store)
        old = self.exported()
        lr.undo_signals("o/a", 1, "sonnet", ("ignored",), "F1")
        self.restore(old)
        item = lr.load()["items"][0]
        self.assertEqual([e["pr"] for e in item["evidence"]], [2])
        self.assertTrue(item["withdrawn_evidence"])
        newer = json.loads(json.dumps(old))
        newer["items"][0].update(text="New wording", revision=item["revision"] + 1)
        self.restore(newer)
        self.assertEqual([e["pr"] for e in lr.load()["items"][0]["evidence"]], [2])

    def test_malformed_local_record_prevents_identity_migration_without_rewriting(self):
        data = {"items": [learned(1), {"id": "L2", "text": "Preserve malformed history"}], "next": 3}
        pr.write_json(lr.path_for(), data)
        before = lr.path_for().read_bytes()
        with self.assertRaises(ValueError):
            lr.load()
        self.assertEqual(lr.path_for().read_bytes(), before)

    def test_identity_migration_preserves_raw_fields_not_used_by_the_read_view(self):
        item = learned(1)
        item["evidence"] = ["unsupported historical evidence"]
        pr.write_json(lr.path_for(), {"items": [item], "next": 2, "historical_metadata": {"keep": True}})
        self.assertRegex(lr.load()["items"][0]["uid"], r"^[0-9a-f]{32}$")
        migrated = pr.read_json(lr.path_for())
        self.assertEqual(migrated["items"][0]["evidence"], item["evidence"])
        self.assertEqual(migrated["historical_metadata"], {"keep": True})

    def test_restored_metadata_union_keeps_the_evidence_window_bounded(self):
        lr.add_lesson("o/a", "Rule", "sam")
        store = lr.load()
        entry = {"repo": "o/a", "model": "sonnet", "finding": "F1", "signal": "ignored"}
        store["items"][0]["evidence"] = [dict(entry, pr=n, at=n) for n in range(1, lr.EVIDENCE_MAX + 1)]
        lr.save(store)
        incoming = self.exported()
        incoming["items"][0]["evidence"] = [dict(entry, pr=n, at=n) for n in range(lr.EVIDENCE_MAX + 1, 2 * lr.EVIDENCE_MAX + 1)]
        self.restore(incoming)
        evidence = lr.load()["items"][0]["evidence"]
        self.assertEqual(len(evidence), lr.EVIDENCE_MAX)
        self.assertEqual({e["pr"] for e in evidence}, set(range(lr.EVIDENCE_MAX + 1, 2 * lr.EVIDENCE_MAX + 1)))

    def test_a_new_signal_after_withdrawal_can_be_recorded_in_the_same_second(self):
        first = {"id": "F1", "title": "Repeated issue", "kind": "style", "path": "a.py"}
        with mock.patch.object(lr, "now", return_value=10):
            lr.record_signal("o/a", 1, "sonnet", first, "ignored")
            lr.record_signal("o/a", 2, "sonnet", dict(first, id="F2"), "ignored")
            lr.undo_signals("o/a", 1, "sonnet", ("ignored",), "F1")
            lr.record_signal("o/a", 1, "sonnet", first, "ignored")
        evidence = lr.load()["items"][0]["evidence"]
        self.assertEqual(next(e["at"] for e in evidence if e["pr"] == 1), 11)

    def test_withdrawal_blocks_a_remote_timestamp_between_original_signal_and_undo(self):
        first = {"id": "F1", "title": "Repeated issue", "kind": "style", "path": "a.py"}
        with mock.patch.object(lr, "now", return_value=10):
            lr.record_signal("o/a", 1, "sonnet", first, "ignored")
            lr.record_signal("o/a", 2, "sonnet", dict(first, id="F2"), "ignored")
        stale = self.exported()
        next(e for e in stale["items"][0]["evidence"] if e["pr"] == 1)["at"] = 20
        with mock.patch.object(lr, "now", return_value=30):
            lr.undo_signals("o/a", 1, "sonnet", ("ignored",), "F1")
            self.restore(stale)
        item = lr.load()["items"][0]
        self.assertEqual([e["pr"] for e in item["evidence"]], [2])
        self.assertEqual(item["withdrawn_evidence"][0]["at"], 30)
        with mock.patch.object(lr, "now", return_value=40):
            lr.record_signal("o/a", 1, "sonnet", first, "ignored")
        self.assertEqual(next(e["at"] for e in lr.load()["items"][0]["evidence"] if e["pr"] == 1), 40)


if __name__ == "__main__":
    unittest.main()
