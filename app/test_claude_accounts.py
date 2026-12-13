"""Unit tests for app/claude_accounts.py (Owner-only Claude account switcher)."""
import tempfile
import unittest
from pathlib import Path

import claude_accounts


class ClaudeAccountsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig = claude_accounts.DATA_FILE
        claude_accounts.DATA_FILE = Path(self.tmp.name) / "claude-accounts.json"
        self.addCleanup(setattr, claude_accounts, "DATA_FILE", self.orig)

    def test_add_switch_disable_remove_and_never_expose_tokens(self):
        tok_a = "sk-ant-oat01-" + "a" * 50
        tok_b = "sk-ant-oat01-" + "b" * 50
        res1 = claude_accounts.add_account("primary-max", tok_a, user="nomad", skip_verify=True)
        self.assertEqual(res1["active"], "primary-max")
        self.assertEqual(claude_accounts.active_token(), (True, tok_a))
        # Ensure raw tokens are never returned by list_accounts
        self.assertNotIn(tok_a, str(res1))

        res2 = claude_accounts.add_account("backup-pro", tok_b, user="nomad", skip_verify=True)
        self.assertEqual(res2["active"], "backup-pro")
        self.assertEqual(claude_accounts.active_token(), (True, tok_b))
        self.assertEqual(set(claude_accounts.all_tokens()), {tok_a, tok_b})

        # 1-click switch back to primary-max
        res3 = claude_accounts.switch_account("primary-max")
        self.assertEqual(res3["active"], "primary-max")
        self.assertEqual(claude_accounts.active_token(), (True, tok_a))

        # Pause Claude (disabled=True overrides secret file with empty token)
        res4 = claude_accounts.disable_active()
        self.assertTrue(res4["disabled"])
        self.assertEqual(claude_accounts.active_token(), (True, ""))

        # Remove backup-pro
        res5 = claude_accounts.remove_account("backup-pro")
        self.assertEqual([a["name"] for a in res5["accounts"]], ["primary-max"])


if __name__ == "__main__":
    unittest.main()
