import json
import os
import tempfile
from pathlib import Path
from unittest import mock

from test_pr_review import Base
import pr_review as pr


def rules(cwd=None):
    return json.loads(pr.reviewer_settings(cwd))["permissions"]["deny"]


def rule(path):
    return "Read(//" + Path(path).as_posix().lstrip("/") + "/**)"


class Settings(Base):
    def test_service_state_the_deny_list_missed_is_denied(self):
        deny = rules()
        for name in ("work/brain/**", "work/repos.json", "work/gate.json", "work/ready.json", "work/reviewers.json", "work/auto_since"):
            self.assertIn(f"Read(//{name})", deny)
        for kept in ("Read(//run/secrets/**)", "Read(//work/findings/**)", "Read(//work/logs/**)"):
            self.assertIn(kept, deny)
        base = json.loads(pr.CLAUDE_SETTINGS)["permissions"]["deny"]
        self.assertEqual(deny[:len(base)], base)

    def test_other_reviews_checkouts_are_denied_and_the_own_one_is_not(self):
        root = pr.DATA / "checkouts"
        own, other, later = root / "o__a-1-own", root / "o__b-2-other", root / "o__c-3-x"
        for d in (own, other, later):
            d.mkdir(parents=True)
        deny = rules(own)
        self.assertIn(rule(other), deny)
        self.assertIn(rule(later), deny)
        self.assertNotIn(rule(own), deny)
        self.assertNotIn(rule(root), deny)
        self.assertNotIn(rule(pr.DATA), deny)

    def test_the_cli_never_expands_file_mentions_in_the_prompt(self):
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "opencode_key", lambda: "contract-key"):
            for model in (None, "sonnet", "oc_x"):
                self.assertEqual(pr.claude_env(model).get("CLAUDE_CODE_DISABLE_ATTACHMENTS"), "1", model)

    def test_checkouts_outside_the_data_folder_leave_the_whole_data_folder_denied(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CHECKOUT_DIR": tmp}):
            own, other = Path(tmp, "o__a-1-own"), Path(tmp, "o__b-2-other")
            own.mkdir()
            other.mkdir()
            deny = rules(own)
            self.assertIn(rule(pr.DATA), deny)
            self.assertIn(rule(other), deny)
            self.assertNotIn(rule(own), deny)
            self.assertNotIn(rule(tmp), deny)

    def test_a_working_folder_that_is_not_a_checkout_gets_only_the_base_rules(self):
        self.assertEqual(rules(Path("/w")), rules())
        self.assertEqual(rules(None), rules())

    def test_the_cli_gets_the_per_review_settings(self):
        root = pr.DATA / "checkouts"
        own, other = root / "o__a-1-own", root / "o__b-2-other"
        own.mkdir(parents=True)
        other.mkdir()
        seen = []

        def fake_run(cmd, **kw):
            seen.append(cmd)
            return mock.Mock(returncode=0, stdout='{"type": "result", "result": "ok"}', stderr="")
        with mock.patch.object(pr, "cli_run", fake_run), mock.patch.object(pr, "secret_values", lambda: []):
            pr.run_claude("p", "s", "sonnet", "low", own)
        self.assertIn(rule(other), json.loads(seen[0][seen[0].index("--settings") + 1])["permissions"]["deny"])

    def test_checkout_mount_is_preserved_and_the_old_volume_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CHECKOUT_DIR": tmp}):
            (pr.DATA / "checkouts" / "left").mkdir(parents=True)
            Path(tmp, "o__b-3-1").mkdir()
            self.assertEqual(pr.checkout_root(), Path(tmp))
            with mock.patch.object(pr, "verify_checkout_storage"):
                pr.clear_checkouts()
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertTrue((pr.DATA / "checkouts" / "left").exists())
