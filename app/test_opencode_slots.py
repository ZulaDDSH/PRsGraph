import threading
import time
import unittest
from unittest import mock

import opencode_direct as direct
import pr_review as pr
from test_opencode_direct import FakeResponse, sse


class Run:
    def __init__(self):
        self.lock, self.now, self.peak, self.timeouts = threading.Lock(), 0, 0, []

    def cli(self, cmd, **kw):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
            self.timeouts.append(kw.get("timeout"))
        time.sleep(0.05)
        with self.lock:
            self.now -= 1
        return mock.Mock(returncode=0, stdout='{"type":"result","result":"A review","is_error":false,"usage":{}}', stderr="")

    def direct(self, req, timeout):
        self.cli(["direct"], timeout=timeout)
        return FakeResponse(sse())


class OpenCodeSlots(unittest.TestCase):
    def run_many(self, model, count, cwd="/work/x"):
        run = Run()
        with mock.patch.object(pr, "cli_run", run.cli), mock.patch.object(pr, "OPENCODE_MODELS", {"oc_ds": "ds"}), mock.patch.object(pr, "opencode_key", lambda: "k"), \
                mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(pr, "usage_add", lambda *a: None), mock.patch.object(direct, "open_stream", run.direct), \
                mock.patch.object(pr, "OPENCODE_SLOT", threading.BoundedSemaphore(2)), mock.patch.object(pr.isolation, "sandbox", mock.MagicMock()):
            threads = [threading.Thread(target=pr.run_claude, args=("p", "S", model, "medium", cwd)) for _ in range(count)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        return run

    def test_no_more_opencode_calls_run_at_once_than_the_slots_allow(self):
        self.assertEqual(self.run_many("oc_ds", 8).peak, 2)

    def test_other_models_are_not_held_by_the_opencode_slots(self):
        self.assertGreater(self.run_many("sonnet", 8).peak, 2)

    def test_no_more_direct_calls_without_tools_run_at_once_than_the_slots_allow(self):
        run = self.run_many("oc_ds", 8, cwd=None)
        self.assertEqual(run.peak, 2)
        self.assertEqual(len(run.timeouts), 8)

    def test_a_call_without_tools_waits_at_most_the_call_timeout_not_the_claude_timeout(self):
        run = self.run_many("oc_ds", 1, cwd=None)
        self.assertEqual(run.timeouts, [pr.OPENCODE_CALL_TIMEOUT])
        self.assertLess(pr.OPENCODE_CALL_TIMEOUT, pr.CLAUDE_TIMEOUT)

    def test_a_call_with_tools_waits_at_most_the_explore_timeout(self):
        self.assertEqual(self.run_many("oc_ds", 1).timeouts, [pr.OPENCODE_EXPLORE_TIMEOUT])


if __name__ == "__main__":
    unittest.main()
