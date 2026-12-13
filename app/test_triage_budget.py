import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import local_model
import triage
import zen


def diff_of(n):
    return "".join(f"diff --git a/f{i}.py b/f{i}.py\n--- a/f{i}.py\n+++ b/f{i}.py\n@@ -1 +1 @@\n-x\n+" + "y" * 9000 + "\n" for i in range(n))


class Budget(Base):
    def test_no_call_runs_past_the_budget_and_none_starts_after_it(self):
        clock = {"now": 1000.0}
        calls = []

        def slow(kind):
            def call(system, prompt, model=None, max_tokens=900, temperature=0.1, timeout=45):
                calls.append((kind, timeout, clock["now"] - 1000.0))
                clock["now"] += min(timeout, 60)
                return ""
            return call
        with mock.patch.object(triage.time, "time", lambda: clock["now"]), mock.patch.object(zen, "triage_model", lambda: "free"), \
                mock.patch.object(zen, "api_key", lambda: "k"), mock.patch.object(zen, "fallback_model", lambda: "go"), \
                mock.patch.object(zen, "complete", slow("zen")), mock.patch.object(zen, "go_complete", slow("go")), \
                mock.patch.object(local_model, "endpoint", lambda: ("", "")):
            self.assertEqual(triage.run(diff_of(10), budget=150), "")
        self.assertTrue(calls)
        for kind, timeout, at in calls:
            self.assertLessEqual(at + timeout, 150, (kind, timeout, at))
        self.assertLessEqual(clock["now"] - 1000.0, 150)


if __name__ == "__main__":
    unittest.main()
