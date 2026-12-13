import json
import os
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import findings as fd
import local_model as lm
from test_learning import block, finding

ENV = {"LOCAL_MODEL_URL": "http://pc.lan:11434/v1/", "LOCAL_MODEL_NAME": "review-filter"}
DRAFT = "Review\n" + block(new=[dict(finding("Prefer a list comprehension"), kind="style"), dict(finding("Token check skips expiry"), kind="security"),
                                dict(finding("Unused import"), kind="style")])


class Response:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.data


class LocalModel(Base):
    def test_budget_limited_timeout_does_not_mark_healthy_endpoint_down(self):
        import urllib.error
        item = dict(finding("Prefer a list comprehension"), kind="style")
        for error in (TimeoutError("budget expired"), urllib.error.URLError(TimeoutError("budget expired"))):
            with self.subTest(error=error), mock.patch.dict(os.environ, ENV), \
                    mock.patch.object(lm.learning, "settings", return_value={"local_filter": True}), \
                    mock.patch.object(lm.time, "time", return_value=100.0), \
                    mock.patch("urllib.request.urlopen", side_effect=[error, Response({"choices": [{"message": {"content": "drop"}}]})]) as opened:
                self.assertEqual(lm.hinted_for("o/a", [item], deadline=100.5), ("", set()))
                self.assertEqual(lm.DOWN["until"], 0)
                self.assertEqual(lm.hinted_for("o/a", [item])[1], {1})
                self.assertEqual(opened.call_count, 2)

    def test_endpoint_failure_with_short_budget_still_sets_cooldown(self):
        item = dict(finding("Prefer a list comprehension"), kind="style")
        with mock.patch.dict(os.environ, ENV), mock.patch.object(lm.learning, "settings", return_value={"local_filter": True}), \
                mock.patch.object(lm.time, "time", return_value=100.0), mock.patch("urllib.request.urlopen", side_effect=ConnectionRefusedError("refused")):
            self.assertEqual(lm.hinted_for("o/a", [item], deadline=100.5), ("", set()))
        self.assertEqual(lm.DOWN["until"], 100.0 + lm.COOLDOWN_SECONDS)

    def test_prediction_timeout_uses_remaining_budget_and_stops_after_exhaustion(self):
        items = [dict(finding("Prefer a list comprehension"), kind="style") for _ in range(3)]
        clock, timeouts = [100.0], []
        def request(req, timeout=None):
            timeouts.append(timeout)
            clock[0] += 0.75
            return Response({"choices": [{"message": {"content": "drop"}}]})
        with mock.patch.dict(os.environ, ENV), mock.patch.object(lm.learning, "settings", return_value={"local_filter": True}), \
                mock.patch.object(lm.time, "time", side_effect=lambda: clock[0]), mock.patch("urllib.request.urlopen", request):
            _, named = lm.hinted_for("o/a", items, deadline=101.0)
        self.assertEqual(timeouts, [1.0, 0.25])
        self.assertEqual(named, {1, 2})

    def test_expired_deadline_skips_predictions_and_long_budget_keeps_normal_timeout(self):
        item = dict(finding("Prefer a list comprehension"), kind="style")
        with mock.patch.dict(os.environ, ENV), mock.patch.object(lm.learning, "settings", return_value={"local_filter": True}), \
                mock.patch.object(lm.time, "time", return_value=100.0), mock.patch("urllib.request.urlopen", side_effect=self.urlopen) as opened:
            self.assertEqual(lm.hinted_for("o/a", [item], deadline=100.0), ("", set()))
            self.assertEqual(lm.hinted_for("o/a", [item], deadline=0), ("", set()))
            opened.assert_not_called()
            lm.hinted_for("o/a", [item], deadline=1000.0)
            self.assertEqual(opened.call_args.kwargs["timeout"], lm.TIMEOUT)
            lm.predict("o/a", item)
            self.assertEqual(opened.call_args.kwargs["timeout"], lm.TIMEOUT)

    def setUp(self):
        super().setUp()
        lm.PING.clear()
        lm.DOWN.update(until=0.0)
        self.addCleanup(lm.DOWN.update, until=0.0)
        self.asked = []

    def urlopen(self, req, timeout=None):
        if req.full_url.endswith("/models"):
            return Response({"data": [{"id": "review-filter:latest"}]})
        body = json.loads(req.data)
        self.asked.append(body["messages"][1]["content"])
        return Response({"choices": [{"message": {"content": "drop" if "comprehension" in body["messages"][1]["content"] else "keep"}}]})

    def test_a_cancelled_review_makes_no_further_local_calls(self):
        trace = mock.Mock(cancelled=True)
        with mock.patch.dict(os.environ, ENV), mock.patch.object(lm.progress, "current", lambda: trace), mock.patch("urllib.request.urlopen") as opened:
            with self.assertRaises(RuntimeError):
                lm.call("/models")
        opened.assert_not_called()

    def test_off_without_the_flag_or_the_environment(self):
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", self.urlopen):
            self.assertEqual(lm.hints("o/a", DRAFT), "")
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        with mock.patch.dict(os.environ, {"LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}):
            self.assertEqual(lm.hints("o/a", DRAFT), "")
            self.assertEqual(lm.status(), {"set": False, "reachable": None, "model": None, "has_model": None})
        self.assertEqual(self.asked, [])

    def test_hints_skip_protected_findings(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", self.urlopen):
            out = lm.hints("o/a", DRAFT)
            self.assertEqual(lm.status(), {"set": True, "reachable": True, "model": "review-filter", "has_model": True})
        self.assertIn("Draft finding 1 (a.py: Prefer a list comprehension)", out)
        self.assertNotIn("Unused import", out)
        self.assertEqual(len(self.asked), 2)
        self.assertFalse(any("Token" in a for a in self.asked))
        self.assertTrue(self.asked[0].startswith("Repository o/a. Draft finding on a.py: Prefer a list comprehension (kind style"))

    def test_protected_findings_do_not_use_up_the_quota_and_keep_their_numbers(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        items = [dict(finding(f"Auth {n}"), kind="security") for n in range(15)] + [dict(finding("Prefer a list comprehension", path="b.py"), kind="style")]
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", self.urlopen):
            out, named = lm.hinted_for("o/a", items)
        self.assertEqual(named, {16})
        self.assertIn("Finding 16 (b.py: Prefer a list comprehension)", out)
        self.assertEqual(len(self.asked), 1)

    def test_eligible_findings_past_the_quota_are_counted_in_the_hint(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        items = []
        for n in range(17):
            items += [dict(finding(f"Auth {n}"), kind="security"), dict(finding("Prefer a list comprehension", path=f"{n}.py"), kind="style")]
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", self.urlopen):
            out, named = lm.hinted_for("o/a", items)
        self.assertEqual((len(self.asked), named), (lm.MAX_FINDINGS, set(range(2, 31, 2))))
        self.assertIn("first 15 eligible findings only; 2 more were not asked", out)

    def test_unreachable_model_adds_nothing(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})

        def down(req, timeout=None):
            raise OSError("refused")
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", down):
            self.assertEqual(lm.hints("o/a", DRAFT), "")
            self.assertEqual(lm.status()["reachable"], False)
        self.assertNotIn("pc.lan", json.dumps(pr.GET_ROUTES["/review/api/learning"]("")[1]))

    def test_a_failed_call_pauses_the_filter_so_later_findings_and_reviews_do_not_wait_again(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        calls = []

        def slow(req, timeout=None):
            calls.append(timeout)
            raise TimeoutError("timed out")
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", slow):
            self.assertEqual(lm.hints("o/a", DRAFT), "")
            self.assertEqual(lm.hints("o/a", DRAFT), "")
        self.assertEqual(calls, [lm.TIMEOUT])
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", self.urlopen), mock.patch.object(lm.time, "time", lambda: lm.DOWN["until"] + 1):
            self.assertIn("comprehension", lm.hints("o/a", DRAFT))

    def test_the_wait_for_a_cold_model_is_longer_than_a_model_load(self):
        self.assertGreaterEqual(lm.TIMEOUT, 30)

    def test_second_check_gets_the_hint(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        seen = []
        with mock.patch.dict(os.environ, ENV), mock.patch("urllib.request.urlopen", self.urlopen), \
                mock.patch.object(pr, "run_claude", lambda prompt, *a, **k: seen.append(prompt) or DRAFT):
            import reviewer
            reviewer.review_part("p", "o/a", "sonnet", "medium", object())
        self.assertIn("<local_model>", seen[1])
        self.assertEqual(fd.extract(DRAFT)[1]["new"][0]["kind"], "style")


if __name__ == "__main__":
    unittest.main()
