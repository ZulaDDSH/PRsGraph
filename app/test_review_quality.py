import json
import unittest
from unittest import mock

import findings as fd
import grading
import prompts
import prose
from test_pr_review import Base


class ReviewQualityTests(Base):
    def test_system_prompt_requires_code_quote_trigger_and_strict_verdict(self):
        self.assertIn("exact code quote", prompts.SYSTEM)
        self.assertIn("concrete caller or input trigger", prompts.SYSTEM)
        self.assertIn("low findings, docs-only findings and advisory notes never flip 'Ship.' to 'Fix first.'", prompts.SYSTEM)
        self.assertIn("do not repeat lint, formatting or test failures already reported by <ci>", prompts.SYSTEM)

    def test_followup_instructions_require_resolution_citation_and_finding_numbers(self):
        follow = fd.followup_instructions("low")
        self.assertIn("cite the new file/line or symbol change", follow)
        self.assertIn('"n": <1-based finding number>', follow)
        self.assertIn('"n": <1-based finding number>', fd.FIRST_INSTRUCTIONS)
        self.assertIn('"n": <1-based finding number>', fd.LIST_SYSTEM)

    def test_extract_preserves_finding_number_and_prose_binds_paraphrased_title(self):
        body = (
            "Fix first.\n\n"
            "1. In `app/auth.py:42`, `token.strip()` throws when `token` is `None` from `load_header()`.\n\n"
            "```" + fd.TAG + "\n"
            + json.dumps({
                "previous": [],
                "new": [{"n": 1, "path": "app/auth.py", "line": 42, "severity": "high", "kind": "correctness",
                         "title": "Missing None guard on auth header"}],
            })
            + "\n```\n"
        )
        text, block = fd.extract(body)
        self.assertEqual(block["new"][0]["n"], 1)
        self.assertEqual(prose.unlisted(text, block["new"]), 0)

    def test_cluster_findings_merges_nearby_paraphrased_issues(self):
        items = [
            {"model": "sonnet", "path": "app/auth.py", "line": 42, "severity": "medium", "kind": "correctness",
             "title": "Missing null guard on user_id"},
            {"model": "opencode", "path": "app/auth.py", "line": 44, "severity": "high", "kind": "correctness",
             "title": "Null guard missing for user_id"},
            {"model": "sonnet", "path": "app/db.py", "line": 10, "severity": "low", "kind": "style",
             "title": "Rename helper variable"},
        ]
        clusters = fd.cluster_findings(items)
        self.assertEqual(len(clusters), 2)
        self.assertEqual(clusters[0]["models"], ["sonnet", "opencode"])
        self.assertEqual(clusters[0]["rep"]["severity"], "high")
        self.assertEqual(clusters[1]["models"], ["sonnet"])

    def test_grading_summary_includes_false_positive_held_rate_and_low_precision(self):
        entries = [
            {"repo": "o/a", "number": 1, "sha": "a" * 40, "model": "noisy", "checker": "sonnet",
             "score": 4, "confirmed": 2, "dropped": 4, "unverified": 1, "held": 1, "missed": 0},
            {"repo": "o/a", "number": 2, "sha": "b" * 40, "model": "solid", "checker": "sonnet",
             "score": 9, "confirmed": 5, "dropped": 0, "unverified": 0, "held": 0, "missed": 0},
        ]
        with mock.patch.object(grading, "entries", return_value=entries):
            got = grading.summary()
        self.assertEqual(got["noisy"]["precision"], 0.33)
        self.assertEqual(got["noisy"]["false_positive_rate"], 0.67)
        self.assertEqual(got["noisy"]["held_rate"], 0.12)
        self.assertTrue(got["noisy"]["low_precision"])
        self.assertEqual(got["solid"]["precision"], 1.0)
        self.assertEqual(got["solid"]["false_positive_rate"], 0.0)
        self.assertFalse(got["solid"]["low_precision"])


if __name__ == "__main__":
    unittest.main()
