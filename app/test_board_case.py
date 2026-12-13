import os
import unittest
from unittest import mock

import board
import findings as fd
import pr_review as pr
import repos
import reviewer
from test_board import BoardBase, Hub, SHA, SHA3, T0
from test_pr_review import stored
from test_repos import case_sensitive

FOLDED = "Old review text only the comment has."


class BoardAcrossSpellings(BoardBase):
    def legacy(self):
        return {"id": 1, "body": f"<!-- pr-review:A -->\n### Automated review (reviewer A)\n_Commit `abcdef1`_\n\n{FOLDED}", "created_at": "2026-01-01T10:00:00Z"}

    def first_board(self):
        hub = self.use(Hub([self.legacy()]))
        self.review(SHA, at=T0, text="Replaced review text.")
        self.post(SHA)
        self.review(SHA, at=T0 + 9000, text="Current review text.")
        self.post(SHA)
        self.assertEqual(hub.deletes(), [1])
        for text in (FOLDED, "Replaced review text.", "Current review text."):
            self.assertIn(text, self.body() + self.archive())
        for kind in ("folded", "reviews", "history"):
            self.assertEqual(os.listdir(pr.DATA / kind), ["o__a"], kind)
        return hub

    def check_after_the_change(self, hub, repo, folder):
        pr.save_review(repo, 1, SHA3, "sonnet", stored("sonnet", T0 + 9100, text="Newest review text.", followup={"since": SHA, "new": []}))
        pr.post_review(repo, 1, SHA3, "sonnet")
        board.refresh(repo, 1)
        body = hub.boards()[0]["body"] + self.archive()
        for text in (FOLDED, "Replaced review text.", "Current review text.", "Newest review text."):
            self.assertIn(text, body)
        self.assertEqual(hub.deletes(), [1])
        for kind in ("folded", "reviews", "history"):
            self.assertEqual(os.listdir(pr.DATA / kind), [folder], kind)
        self.assertEqual(len(board.folded(repo, 1)), 1)

    def test_an_env_spelling_change_keeps_the_folded_and_saved_reviews_on_the_board(self):
        hub = self.first_board()
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            self.check_after_the_change(hub, "O/A", "O__A")

    def test_a_move_to_settings_keeps_the_folded_and_saved_reviews_on_the_board(self):
        hub = self.first_board()
        with mock.patch.object(pr, "ENV_REPOS", ["o/b"]), mock.patch.object(pr, "REPOS", ["o/b"]), mock.patch.object(repos, "stored", lambda: ["O/a"]):
            repos.refresh()
            self.check_after_the_change(hub, "O/a", "O__a")

    def test_a_rendering_without_a_new_review_still_has_them(self):
        self.first_board()
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            body = "".join(e["body"] for e in board.gather("O/A", 1)["entries"])
            for text in (FOLDED, "Replaced review text.", "Current review text."):
                self.assertIn(text, body)

    def test_another_repository_is_not_taken_for_the_same_one(self):
        self.first_board()
        with mock.patch.object(pr, "REPOS", ["o/a", "o/ab"]):
            self.assertEqual(board.folded("o/ab", 1), {})
            self.assertEqual(board.stored("o/ab", 1, None), [])
            self.assertEqual(sorted(os.listdir(pr.DATA / "folded")), ["o__a"])


class PendingAcrossSpellings(BoardBase):
    def note(self, number):
        return {"repo": "o/a", "number": number, "model": "oc_kimi", "sha": SHA, "started": 5,
                "before": {"findings": [], "rounds": [], "next": 1, "closed": None}}

    def test_interrupted_writes_under_the_old_spelling_are_settled_after_a_change(self):
        for number in (1, 2):
            pr.write_json(reviewer.pending_path("o/a", number, "oc_kimi"), self.note(number))
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            reviewer.recover_all()
            self.assertEqual(os.listdir(pr.DATA / "findings-pending"), ["O__A"])
            self.assertEqual(os.listdir(pr.DATA / "findings-pending" / "O__A"), [])
            self.assertEqual(fd.load("O/A", 2, "oc_kimi")["rounds"], [])
            self.assertEqual(sorted(os.listdir(pr.DATA / "findings")), ["O__A"])

    @unittest.skipUnless(case_sensitive(), "needs a case-sensitive file system, like the server's")
    def test_a_note_in_each_spelling_is_found_and_settled(self):
        pr.write_json(reviewer.pending_path("o/a", 1, "oc_kimi"), self.note(1))
        old = pr.DATA / "findings-pending" / "o__a"
        old.rename(pr.DATA / "findings-pending" / "O__A")
        pr.write_json(pr.DATA / "findings-pending" / "o__a" / "2-oc_kimi.json", self.note(2))
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            reviewer.recover_all()
            self.assertEqual(os.listdir(pr.DATA / "findings-pending"), ["O__A"])
            self.assertEqual(os.listdir(pr.DATA / "findings-pending" / "O__A"), [])


if __name__ == "__main__":
    unittest.main()
