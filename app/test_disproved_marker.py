import unittest

from test_pr_review import Base  # sets REPOS before pr_review is imported
import blocking as bl
import findings as fd
import pr_review as pr
from test_learning import finding, tracked
from test_ready import done, row
from test_review_threads import B, store_with

DISPROVED = {"by": "dev", "reason": "DISPROVED — the loop exits on line 9", "check": {"verdict": "upheld"}}


class Marker(Base):
    def test_the_checklist_line_on_the_board_says_disproved_and_by_whom(self):
        import checklist
        f = dict(store_with({"id": "F1", "path": "a.py", "line": 9, "title": "Rename"})["findings"][0], explained=DISPROVED)
        self.assertTrue(checklist.line("sonnet", f, lambda t: t, " ").endswith("(`a.py:9`) — **Disproved** by dev"))
        explained = dict(f, explained={"by": "dev", "reason": "kept on purpose", "check": {"verdict": "upheld"}})
        self.assertTrue(checklist.line("sonnet", explained, lambda t: t, " ").endswith("(`a.py:9`) — Explained by dev"))
        waiting = dict(f, explained=dict(DISPROVED, check=None))
        self.assertTrue(checklist.line("sonnet", waiting, lambda t: t, " ").endswith("(`a.py:9`) — disproval by dev waiting for its check"))
        failed = dict(f, explained=dict(DISPROVED, check={"verdict": "failed"}))
        self.assertTrue(checklist.line("sonnet", failed, lambda t: t, " ").endswith("the check of the disproval by dev gave no answer"))
        self.assertTrue(checklist.line("sonnet", dict(f, explained=None), lambda t: t, " ").endswith("(`a.py:9`)"))

    def test_the_comment_says_disproved_and_by_whom(self):
        f = dict(store_with({"id": "F1", "path": "a.py", "line": 9, "title": "Rename"})["findings"][0], explained=DISPROVED)
        self.assertIn("**Disproved by dev**: Rename", fd.status_markdown(store_with(f), B, lambda t: t))
        self.assertIn("**Explanation being checked**: Rename", fd.status_markdown(store_with(dict(f, explained=dict(DISPROVED, check=None))), B, lambda t: t))
        plain = dict(f, explained={"by": "dev", "reason": "kept on purpose", "check": {"verdict": "upheld"}})
        self.assertIn("**Explained by the team**: Rename", fd.status_markdown(store_with(plain), B, lambda t: t))

    def test_the_merge_block_status_counts_disproved_findings(self):
        self.assertEqual(bl.state_for([], 2), ("success", "No open findings block merging; 2 disproved"))
        self.assertEqual(bl.state_for([]), ("success", "No open findings block merging"))

    def test_the_list_does_not_count_a_disproved_finding_as_open(self):
        done()
        store = tracked("o/a", 5, [finding("Loop never exits", severity="medium"), finding("Null deref", severity="medium")])
        store["findings"][0]["explained"] = dict(DISPROVED, url="u", at=1)
        fd.save("o/a", 5, "sonnet", store)
        outcome = pr.review_fields(row())["review_outcome"]
        self.assertEqual((outcome["open"], outcome["by_model"], outcome["disproved"]), (1, {"sonnet": 1}, 1))


if __name__ == "__main__":
    unittest.main()
