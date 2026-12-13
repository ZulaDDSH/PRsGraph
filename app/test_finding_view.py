import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from test_pr_review import Base, SHA, put  # sets REPOS before pr_review is imported
import findings as fd
import pr_review as pr
import ready as rd
from test_learning import finding, tracked

OLDER = "c" * 40


class CurrentFindingsInTheReview(Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "REPOS", ["o/a"]),
                        mock.patch.object(rd, "soon", lambda *a: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.store = tracked("o/a", 1, [finding("Null deref", severity="high")])
        put("sonnet", 100, findings=fd.snapshot(self.store), findings_listed=True)

    def call(self, method, path, body=None):
        headers = {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": "nomad", "X-Requested-With": "pr-review"}
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def view(self, sha=SHA):
        return self.call("GET", f"/review/api/review?repo=o%2Fa&n=1&sha={sha}&model=sonnet")[1]

    def status(self, new):
        return self.call("POST", "/review/api/finding", {"repo": "o/a", "number": 1, "model": "sonnet", "id": "F1", "status": new})

    def test_dismiss_and_reopen_show_in_a_reloaded_review_and_in_readiness(self):
        self.assertEqual([(f["id"], f["status"]) for f in self.view()["findings"]], [("F1", "open")])
        self.assertEqual(self.status("dismissed")[0], 200)
        for _ in range(2):
            out = self.view()
            self.assertEqual(([(f["id"], f["status"]) for f in out["findings"]], out["findings_current"]), ([("F1", "dismissed")], True))
        self.assertEqual(rd.tracked("o/a", 1), [])
        self.assertEqual(self.status("open")[0], 200)
        self.assertEqual([(f["id"], f["status"]) for f in self.view()["findings"]], [("F1", "open")])
        self.assertEqual([f["id"] for _, f in rd.tracked("o/a", 1)], ["F1"])

    def test_a_snapshot_saved_as_dismissed_shows_a_finding_reopened_since(self):
        put("sonnet", 100, findings=[dict(fd.snapshot(self.store)[0], status="dismissed")], findings_listed=True)
        self.status("dismissed")
        self.status("open")
        self.assertEqual(self.view()["findings"][0]["status"], "open")

    def test_an_older_review_uses_the_state_a_later_review_left(self):
        put("sonnet", 50, findings=fd.snapshot(self.store), findings_listed=True)
        pr.save_review("o/a", 1, OLDER, "sonnet", {"state": "done", "model": "sonnet", "finished": 10, "findings": fd.snapshot(self.store)})
        store = fd.load("o/a", 1, "sonnet")
        store["findings"][0]["status"] = "resolved"
        fd.save("o/a", 1, "sonnet", store)
        self.assertEqual(self.view(OLDER)["findings"][0]["status"], "resolved")

    def test_explanations_reach_the_review_view(self):
        store = fd.load("o/a", 1, "sonnet")
        store["findings"][0]["explained"] = {"by": "dev", "reason": "internal tool", "url": "https://github.com/o/a/pull/1#c1", "at": 5}
        fd.save("o/a", 1, "sonnet", store)
        self.assertEqual(self.view()["findings"][0]["explained"], {"by": "dev", "reason": "internal tool", "url": "https://github.com/o/a/pull/1#c1", "accepted": None, "check": None})
        self.assertIsNone(fd.snapshot(self.store)[0]["explained"])

    def test_effective_open_state_matches_readiness_for_both_comment_styles(self):
        store = fd.load("o/a", 1, "sonnet")
        f = store["findings"][0]
        f["status"] = "resolved"
        fd.save("o/a", 1, "sonnet", store)
        for style, expected in (("board", True), ("separate", False)):
            pr.update_settings({"comment_style": style})
            item = self.view()["findings"][0]
            self.assertEqual((item["counts_open"], item["awaiting_confirmation"]), (expected, expected))
            self.assertEqual(bool(rd.tracked("o/a", 1)), expected)
        pr.update_settings({"comment_style": "board"})
        f["fixed"] = {"sha": SHA}
        fd.save("o/a", 1, "sonnet", store)
        item = self.view()["findings"][0]
        self.assertEqual((item["counts_open"], item["awaiting_confirmation"]), (False, False))

    def test_an_unreadable_store_keeps_the_saved_list_and_says_it_is_not_current(self):
        fd.path_for("o/a", 1, "sonnet").unlink()
        out = self.view()
        self.assertEqual(([f["status"] for f in out["findings"]], out["findings_current"]), (["open"], False))

    def test_malformed_json_and_invalid_store_keep_the_saved_list_read_only(self):
        for content in ("{broken", json.dumps({"findings": [{"id": "invalid"}]})):
            with self.subTest(content=content):
                fd.path_for("o/a", 1, "sonnet").write_text(content, encoding="utf-8")
                status, out = self.call("GET", f"/review/api/review?repo=o%2Fa&n=1&sha={SHA}&model=sonnet")
                self.assertEqual(status, 200)
                self.assertEqual(([f["status"] for f in out["findings"]], out["findings_current"]), (["open"], False))

    def test_reviews_without_a_findings_list_are_left_alone(self):
        pr.save_review("o/a", 1, OLDER, "sonnet", {"state": "failed", "model": "sonnet", "finished": 10, "error": "x"})
        out = self.view(OLDER)
        self.assertNotIn("findings", out)
        self.assertNotIn("findings_current", out)


if __name__ == "__main__":
    unittest.main()
