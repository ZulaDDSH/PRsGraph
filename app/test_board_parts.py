import unittest

from test_pr_review import Base  # sets REPOS before pr_review is imported
import board

HEAD = "### Review by reviewer A\n_Commit `9487400`_\n\n"


class Verdict(Base):
    def test_a_multi_part_review_shows_its_worst_parts_verdict_not_the_part_heading(self):
        body = HEAD + "## Part 1 of 2\n\nShip.\n\nNothing here.\n\n## Part 2 of 2\n\n**Fix first.**\n\n1. A bug.\n"
        self.assertEqual(board.verdict_of(body), "Fix first.")
        self.assertEqual(board.verdict_of(body.replace("**Fix first.**", "Ship.")), "Ship.")

    def test_a_single_part_review_is_unchanged(self):
        self.assertEqual(board.verdict_of(HEAD + "**Ship.**\n\nLooks fine.\n"), "Ship.")
        self.assertEqual(board.verdict_of(HEAD + "Fix first.\n\n1. A bug.\n"), "Fix first.")


if __name__ == "__main__":
    unittest.main()
