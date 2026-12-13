"""Tests ensuring Meta (Ember 1.1) reviews use Second Check and external prose matching."""
import unittest
from unittest import mock

import pr_review as pr
import reviewer


class EmberSecondCheck(unittest.TestCase):
    def test_is_external_includes_meta_models(self):
        self.assertTrue(reviewer._is_external("ember_1_1"))
        self.assertFalse(reviewer._is_external("sonnet"))
        self.assertFalse(reviewer._is_external("opus"))

    def test_review_pass_skips_claude_self_verify_for_ember(self):
        with mock.patch.object(pr, "load_settings", return_value=dict(pr.DEFAULTS, verify=True)), \
                mock.patch.object(pr, "system_with_notes", side_effect=lambda s, r: s), \
                mock.patch.object(pr, "run_claude", return_value="Ship.") as run:
            text, draft, verified, grade, access = reviewer.review_pass("diff", "o/a", "ember_1_1", "medium", work="/tmp")
            self.assertEqual((text, draft, verified, grade, access), ("Ship.", "Ship.", False, None, True))
            self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
