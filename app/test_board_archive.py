import unittest
from unittest import mock

import board
import pr_review as pr
from comment_format import MAX_COMMENT
from test_board import BoardBase, Hub, SHA, SHA2, SHA3, T0
from test_pr_review import stored


def old_archive(cid, key, text):
    return {"id": cid, "body": f"{board.ARCHIVE_PREFIX}{key} -->\nArchived copy of a review that did not fit in the review summary comment.\n\n"
                               f"{board.STUB_OPEN}{text}{board.STUB_CLOSE}", "created_at": "2026-01-03T10:00:00Z"}


class ArchiveBase(BoardBase):
    def archives(self):
        return [c for c in self.hub.comments if c["body"].startswith(board.ARCHIVE_LOG)]

    def posts(self):
        return [w for w in self.hub.writes if w[0] == "POST"]


class OneArchive(ArchiveBase):
    def test_a_newer_review_pushes_the_older_one_into_one_archive_comment_that_is_then_edited(self):
        hub = self.use(Hub())
        self.review(SHA, text="Fix first. First review text.", at=T0)
        self.post(SHA)
        self.assertEqual((len(hub.comments), self.archives()), (1, []))
        self.review(SHA2, text="Fix first. Second review text.", at=T0 + 100)
        self.post(SHA2)
        self.assertEqual(len(self.archives()), 1)
        self.assertEqual(len(self.posts()), 2)
        self.assertIn("First review text.", self.archives()[0]["body"])
        self.assertNotIn("First review text.", self.body())
        self.review(SHA3, text="Fix first. Third review text.", at=T0 + 200)
        self.post(SHA3)
        archive = self.archives()
        self.assertEqual((len(archive), len(self.posts()), len(hub.comments)), (1, 2, 2))
        text = archive[0]["body"]
        self.assertLess(text.index("Second review text."), text.index("First review text."))
        self.assertNotIn("Third review text.", text)
        self.assertIn("Third review text.", self.body())
        self.assertIn(f"Earlier reviews: [archive]({archive[0]['html_url']})", self.body())
        self.assertIn(f"[summary comment]({hub.boards()[0]['html_url']})", text)
        writes = len(hub.writes)
        board.publish("o/a", 1)
        self.assertEqual(len(hub.writes), writes)

    def test_a_late_review_of_an_older_commit_edits_in_place_and_adds_no_comment(self):
        hub = self.use(Hub())
        self.review(SHA, text="Fix first. First review text.", at=T0)
        self.review(SHA3, text="Fix first. Third review text.", at=T0 + 200)
        self.post(SHA)
        self.post(SHA3)
        before = ([c["id"] for c in hub.comments], len(self.posts()))
        late = "c" * 40
        self.review(late, text="Fix first. Late review text.", at=T0 + 50)
        self.post(late)
        self.assertEqual(([c["id"] for c in hub.comments], len(self.posts())), before)
        text = self.archives()[0]["body"]
        self.assertLess(text.index("Late review text."), text.index("First review text."))
        self.assertIn("commit ccccccc", text)

    def test_the_first_heading_names_the_latest_commit_and_the_archive_link_comes_with_the_archive(self):
        self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA, at=T0)
        self.post(SHA)
        self.assertTrue(self.body().split("\n\n")[1].startswith("### Latest review (`abcdef1`): 1 open finding to fix\n"))
        self.assertNotIn("Earlier reviews:", self.body())
        self.review(SHA2, text="Fix first. Newer.", at=T0 + 100, followup={"since": SHA, "new": []})
        self.post(SHA2)
        self.assertTrue(self.body().split("\n\n")[1].startswith("### Latest review (`1234567`): 1 open finding to fix\n"))
        self.assertIn("Earlier reviews: [archive](", self.body())

    def test_the_archive_entry_is_a_collapsed_summary_with_reviewer_commit_time_and_verdict(self):
        self.use(Hub())
        self.review(SHA, text="Fix first. First review text.", at=T0)
        self.post(SHA)
        self.review(SHA2, text="Ship.", at=T0 + 100)
        self.post(SHA2)
        text = self.archives()[0]["body"]
        self.assertTrue(text.startswith(board.ARCHIVE_LOG + "\n_Earlier reviews of this pull request."))
        self.assertIn(f"<details><summary>Reviewer A · commit abcdef1 · {board.when(T0)} · Fix first. First review text.</summary>", text)
        self.assertTrue(text.endswith("</details>"))


class Migration(ArchiveBase):
    def crowded(self):
        old = [old_archive(2, f"A:abcdef1:{T0 - 2000}", "### Review by reviewer A\n_Commit `abcdef1`_\n\nFix first. Old first text."),
               old_archive(3, f"A:abcdef1:{T0 - 1000}", "### Review by reviewer A\n_Commit `abcdef1`_\n\nFix first. Old second text.")]
        return self.use(Hub([{"id": 1, "body": board.MARKER + "\nold board"}] + old))

    def trace(self):
        seen, real = [], self.hub.gh_write

        def spy(method, path, payload, **kw):
            body = (payload or {}).get("body") or ""
            seen.append((method, "archive" if body.startswith(board.ARCHIVE_LOG) else path.rsplit("/", 1)[-1]))
            return real(method, path, payload, **kw)
        patch = mock.patch.object(pr, "gh_write", spy)
        patch.start()
        self.addCleanup(patch.stop)
        return seen

    def test_old_per_review_archive_comments_are_folded_into_the_single_archive_and_deleted_after_it_is_written(self):
        hub = self.crowded()
        seen = self.trace()
        self.review(SHA2, text="Ship. Newest.", at=T0 + 9000)
        self.post(SHA2)
        self.assertEqual(len(self.archives()), 1)
        text = self.archives()[0]["body"]
        self.assertLess(text.index("Old second text."), text.index("Old first text."))
        self.assertEqual(sorted(hub.deletes()), [2, 3])
        self.assertEqual(sorted(hub.ids()), sorted([1, self.archives()[0]["id"]]))
        self.assertLess(seen.index(("POST", "archive")), seen.index(("DELETE", "2")))
        self.assertTrue(all(k[0] != "DELETE" for k in seen[:seen.index(("POST", "archive"))]))
        self.assertEqual(board.folded("o/a", 1).keys(), {f"A:abcdef1:{T0 - 2000}", f"A:abcdef1:{T0 - 1000}"})

    def test_nothing_is_deleted_when_the_archive_could_not_be_written(self):
        hub = self.crowded()
        real = hub.gh_write

        def refuse(method, path, payload, **kw):
            if method in ("POST", "PATCH") and payload["body"].startswith(board.ARCHIVE_LOG):
                raise OSError("boom")
            return real(method, path, payload, **kw)
        self.review(SHA2, text="Ship. Newest.", at=T0 + 9000)
        with mock.patch.object(pr, "gh_write", refuse):
            with self.assertRaises(OSError):
                self.post(SHA2)
        self.assertEqual((hub.deletes(), hub.ids()), ([], [1, 2, 3]))

    def test_a_failed_delete_is_reported_and_retried_without_a_second_archive(self):
        hub = self.crowded()
        real = hub.gh_write

        def flaky(method, path, payload, **kw):
            if method == "DELETE":
                raise OSError("boom")
            return real(method, path, payload, **kw)
        self.review(SHA2, text="Ship. Newest.", at=T0 + 9000)
        with mock.patch.object(pr, "gh_write", flaky), mock.patch.object(pr.errorlog, "warn") as warn:
            self.post(SHA2)
        self.assertEqual(warn.call_args.kwargs["message"], "remaining: archive x2")
        self.assertEqual(sorted(hub.ids()[:3]), [1, 2, 3])
        board.publish("o/a", 1)
        self.assertEqual(sorted(hub.deletes()), [2, 3])
        self.assertEqual(len(self.archives()), 1)
        self.assertEqual(len(hub.comments), 2)

    def test_an_old_archive_comment_without_a_review_text_is_left_alone(self):
        hub = self.use(Hub([{"id": 1, "body": board.MARKER + "\nold"}, {"id": 2, "body": f"{board.ARCHIVE_PREFIX}A:abcdef1:9 -->\nArchived copy"}]))
        self.review(SHA2, text="Ship.", at=T0 + 9000)
        with mock.patch.object(pr.errorlog, "warn") as warn:
            self.post(SHA2)
        self.assertEqual((hub.deletes(), 2 in hub.ids()), ([], True))
        self.assertEqual(warn.call_args.kwargs["message"], "remaining: archive")


class Size(ArchiveBase):
    def test_the_archive_stays_within_a_comment_and_the_oldest_entries_keep_their_summary_line(self):
        hub = self.use(Hub())
        shas = [f"{i + 1:07x}" + "a" * 33 for i in range(10)]
        for i, sha in enumerate(shas):
            self.review(sha, text=f"Fix first. Verdict line {i}.\n\nBODY{i} " + "z" * 12000, at=T0 + i * 100)
            self.post(sha)
        self.assertEqual(len(self.archives()), 1)
        text = self.archives()[0]["body"]
        self.assertLessEqual(len(text), MAX_COMMENT)
        self.assertEqual(len(hub.comments), 2)
        self.assertIn("BODY9 ", self.body())
        self.assertIn("BODY8 ", text)
        self.assertNotIn("BODY0 ", text)
        for i in range(9):
            self.assertIn(f"commit {i + 1:07x} · {board.when(T0 + i * 100)} · Fix first. Verdict line {i}.</summary>", text)
        self.assertLess(text.index("Verdict line 8."), text.index("Verdict line 0."))
        self.assertIn("_The full review no longer fits in this comment._", text)

    def test_a_record_too_long_for_one_comment_is_cut_never_posted_twice(self):
        hub = self.use(Hub())
        for i in range(400):
            sha = f"{i + 1:07x}" + "b" * 33
            pr.save_review("o/a", 1, sha, "sonnet", stored("sonnet", T0 + i, text=f"Fix first. Verdict line {i} " + "v" * 80))
            pr.update_review("o/a", 1, sha, "sonnet", posted={"url": f"https://github.com/o/a/pull/1#issuecomment-{9000 + i}"})
        hub.comments.append({"id": 9999, "body": board.MARKER + "\nold", "html_url": "u", "created_at": "2026-01-01T00:00:00Z"})
        board.publish("o/a", 1)
        self.assertEqual(len(self.archives()), 1)
        self.assertLessEqual(len(self.archives()[0]["body"]), MAX_COMMENT)
        self.assertEqual(len(hub.comments), 2)


if __name__ == "__main__":
    unittest.main()
