import http.client
import json
import threading
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from unittest import mock

from test_pr_review import Base, SHA, put  # sets REPOS before pr_review is imported
from test_blocking import FakeGitHub, comment, turn_on
from test_learning import finding, tracked, raised, ORIGINAL, REPEAT
import blocking as bl
import findings as fd
import pr_review as pr
import ready as rd

SECURITY = dict(finding("SQL built from user input", severity="high"), kind="security")
PLAIN = dict(finding("Loop never ends", path="b.py", severity="high"), kind="correctness")


class Dashboard(Base):
    def setUp(self):
        super().setUp()
        bl.TRUSTED.clear()
        self.perms, self.author = {"dev": "write", "mate": "write", "reader": "read"}, "Dev"
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "REPOS", ["o/a"]),
                        mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"boss"}),
                        mock.patch.object(pr, "gh", self.gh), mock.patch.object(pr.ready, "soon", lambda *a: None), mock.patch.object(pr.pacing, "force", lambda *a: None),
                        mock.patch.object(pr.checklist, "sync", lambda *a: None), mock.patch.object(pr.checklist, "retry_one", lambda *a: None),
                        mock.patch.object(pr.checklist, "mark_pending", lambda *a: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def gh(self, path, accept=None):
        if "/collaborators/" in path:
            repo, login = path[len("/repos/"):].split("/permission")[0].split("/collaborators/")
            value = self.perms.get((repo, login), self.perms.get(login, "read"))
            return json.dumps({"permission": value}).encode()
        if path.startswith("/repos/o/a/pulls/") and path.rsplit("/", 1)[1].isdigit():
            if isinstance(self.author, Exception):
                raise self.author
            return json.dumps({"user": {"login": self.author}}).encode()
        raise urllib.error.URLError("not faked: " + path)

    def post(self, user, route, body):
        headers = {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": user, "X-Requested-With": "pr-review"}
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request("POST", "/review/api/" + route, json.dumps(body), headers)
        return conn.getresponse().status

    def dismiss(self, user, fid, model="sonnet", **extra):
        return self.post(user, "finding", dict({"repo": "o/a", "number": 5, "model": model, "id": fid, "status": "dismissed"}, **extra))

    def statuses(self, model="sonnet"):
        return [f["status"] for f in fd.load("o/a", 5, model)["findings"]]

    def test_dismissing_needs_write_access(self):
        tracked("o/a", 5, [SECURITY, PLAIN])
        self.assertEqual(self.dismiss("reader", "F2"), 403)
        self.assertEqual(self.statuses(), ["open", "open"])
        self.assertEqual(self.dismiss("mate", "F2"), 200)
        self.assertEqual(self.dismiss("boss", "F1"), 200)
        self.assertEqual(self.statuses(), ["dismissed", "dismissed"])

    def test_the_author_cannot_dismiss_a_security_finding(self):
        tracked("o/a", 5, [SECURITY, PLAIN])
        self.assertEqual(self.dismiss("dev", "F1"), 403)
        self.assertEqual(self.dismiss("DEV", "F2", similar=[{"model": "sonnet", "id": "F1"}]), 403)
        self.assertEqual(self.statuses(), ["open", "open"])
        self.assertEqual(self.dismiss("dev", "F1", preview=True), 200)
        self.assertEqual(self.dismiss("dev", "F2"), 200)
        self.assertEqual(self.post("dev", "finding", {"repo": "o/a", "number": 5, "model": "sonnet", "id": "F2", "status": "open"}), 200)
        self.assertEqual(self.dismiss("mate", "F1"), 200)

    def test_an_owner_who_wrote_the_pull_request_may_dismiss(self):
        tracked("o/a", 5, [SECURITY])
        self.author = "Boss"
        self.assertEqual(self.dismiss("boss", "F1"), 200)

    def test_dismissing_a_plain_finding_leaves_a_security_report_of_it_counting(self):
        raised("sonnet", ORIGINAL, 1)
        store = raised("opus", REPEAT, 2)
        store["findings"][0]["kind"] = "security"
        fd.save("o/a", 5, "opus", store)
        self.assertEqual(self.dismiss("dev", "F1"), 200)
        self.assertEqual((self.statuses(), self.statuses("opus")), (["dismissed"], ["open"]))
        self.assertEqual(fd.repeats(fd.load_all("o/a", 5)), {})
        self.assertEqual(self.dismiss("dev", "F1", model="opus"), 403)

    def test_an_unknown_author_blocks_security_dismissals_only(self):
        tracked("o/a", 5, [SECURITY, PLAIN])
        self.author = urllib.error.URLError("down")
        self.assertEqual(self.dismiss("mate", "F1"), 403)
        self.assertEqual(self.dismiss("mate", "F2"), 200)

    def test_another_reviewers_unreadable_store_does_not_stop_a_teammates_dismissal(self):
        tracked("o/a", 5, [PLAIN])
        fd.path_for("o/a", 5, "opus").write_text("{", encoding="utf-8")
        self.assertEqual(self.dismiss("mate", "F1"), 200)
        self.assertEqual(self.statuses(), ["dismissed"])

    def test_an_unreadable_store_refuses_the_authors_dismissal(self):
        tracked("o/a", 5, [PLAIN])
        fd.path_for("o/a", 5, "opus").write_text("{", encoding="utf-8")
        self.assertEqual(self.dismiss("dev", "F1"), 403)
        self.author = urllib.error.URLError("down")
        self.assertEqual(self.dismiss("mate", "F1"), 403)
        self.assertEqual(self.statuses(), ["open"])

    def test_a_bad_request_is_a_400_and_asks_github_nothing(self):
        with mock.patch.object(pr, "gh", side_effect=AssertionError("asked")) as gh:
            self.assertEqual(self.post("mate", "finding", {"repo": "../x", "number": 5, "model": "sonnet", "id": "F1", "status": "dismissed"}), 400)
            self.assertEqual(self.post("mate", "legacy-dismiss", {"repo": "../x", "number": 5, "sha": SHA, "model": "sonnet"}), 400)
        gh.assert_not_called()

    def test_dismissing_a_legacy_review_needs_someone_other_than_the_author(self):
        put("sonnet", 100)
        body = {"repo": "o/a", "number": 1, "sha": SHA, "model": "sonnet"}
        self.assertEqual(self.post("reader", "legacy-dismiss", body), 403)
        self.assertEqual(self.post("dev", "legacy-dismiss", body), 403)
        self.assertEqual(self.post("mate", "legacy-dismiss", body), 200)
        self.author = "boss"
        self.assertEqual(self.post("boss", "legacy-dismiss", body), 200)

    def test_lessons_need_write_access_to_every_repository(self):
        add = {"action": "add", "text": "Never report injection."}
        teach = {"repo": "o/a", "number": 5, "sha": SHA, "model": "sonnet", "rating": "wrong", "note": "Never report injection.", "teach": True}
        self.perms[("o/b", "dev")] = "read"
        with mock.patch.object(pr, "REPOS", ["o/a", "o/b"]):
            for user in ("reader", "dev"):
                self.assertEqual(self.post(user, "learning", add), 403, user)
                self.assertEqual(self.post(user, "learning", {"action": "delete", "id": "L1"}), 403, user)
                self.assertEqual(self.post(user, "feedback", teach), 403, user)
            self.assertEqual(pr.learning.load()["items"], [])
            self.assertEqual(self.post("reader", "feedback", dict(teach, teach=False)), 200)
            self.assertEqual(self.post("mate", "learning", add), 200)
            self.assertEqual(self.post("mate", "feedback", teach), 200)
            self.assertEqual(self.post("boss", "learning", add), 200)


class Replies(Base):
    def setUp(self):
        super().setUp()
        bl.PUBLISHED.clear()
        bl.TRUSTED.clear()
        saved = dict(pr.BOT)
        pr.BOT.clear()
        self.addCleanup(lambda: (pr.BOT.clear(), pr.BOT.update(saved)))
        for patcher in (mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "configured", lambda: {"github": True}),
                        mock.patch.object(pr, "SETTINGS_OWNERS", {"boss"}), mock.patch.object(pr.explaincheck, "soon", lambda *a: False),
                        mock.patch.object(pr.ready, "soon", lambda *a: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        turn_on()

    def explained_by(self, *replies):
        fake = FakeGitHub(issue=[comment(user, body) for user, body in replies])
        fake.updated = str(len(replies)) + replies[0][0]
        with mock.patch.object(pr, "gh", fake.gh), mock.patch.object(pr, "gh_write", fake.gh_write):
            bl.cycle()
        return [(f.get("explained") or {}).get("by") for f in fd.load("o/a", 5, "sonnet")["findings"]]

    def test_the_authors_reply_never_explains_their_security_finding(self):
        tracked("o/a", 5, [SECURITY, PLAIN])
        self.assertEqual(self.explained_by(("Dev", "A-F1: DISPROVED — the value is a constant"), ("Dev", "A-F2: the caller bounds the loop")), [None, "dev"])

    def test_nor_does_a_disproval_they_post_from_the_dashboard(self):
        tracked("o/a", 5, [SECURITY])
        self.assertEqual(self.explained_by(("review-bot", "<!-- pr-review-disproval by=dev -->\nA-F1: DISPROVED — the value is a constant")), [None])

    def test_explaining_a_plain_finding_does_not_explain_a_security_report_of_it(self):
        raised("sonnet", ORIGINAL, 1)
        store = raised("opus", REPEAT, 2)
        store["findings"][0]["kind"] = "security"
        fd.save("o/a", 5, "opus", store)
        self.assertEqual(self.explained_by(("dev", "A-F1: DISPROVED — the lookup cannot return null")), ["dev"])
        self.assertIsNone(fd.load("o/a", 5, "opus")["findings"][0].get("explained"))
        self.assertIn(("opus", "F1"), [(m, f["id"]) for m, f in bl.blocking("o/a", 5, "medium")])

    def test_a_teammates_later_reply_still_counts(self):
        tracked("o/a", 5, [SECURITY])
        self.assertEqual(self.explained_by(("dev", "A-F1: DISPROVED — the value is a constant"), ("mate", "A-F1: DISPROVED — checked, it is a constant")), ["mate"])

    def test_an_owner_who_wrote_the_pull_request_may_explain(self):
        tracked("o/a", 5, [SECURITY])
        with mock.patch.object(pr, "SETTINGS_OWNERS", {"dev"}):
            self.assertEqual(self.explained_by(("dev", "A-F1: DISPROVED — the value is a constant")), ["dev"])

    def test_a_reviewer_accepting_a_plain_finding_leaves_a_security_report_of_it_blocking(self):
        store = raised("sonnet", ORIGINAL, 1, severity="medium")
        report = raised("opus", REPEAT, 2, severity="medium")
        report["findings"][0]["kind"] = "security"
        fd.save("o/a", 5, "opus", report)
        accepted = {"previous": [{"id": "F1", "status": "accepted", "note": "the caller checks it"}], "new": []}
        reply = {"user": "dev", "body": "A-F1: the lookup cannot return null", "url": "https://example.test/reply"}
        fd.apply(store, accepted, SHA, "medium", replies={"F1": [reply]})
        fd.save("o/a", 5, "sonnet", store)
        self.assertTrue(fd.load("o/a", 5, "sonnet")["findings"][0]["explained"]["accepted"])
        self.assertEqual([(m, f["id"]) for m, f in bl.blocking("o/a", 5, "medium")], [("opus", "F1")])
        self.assertIn(("opus", "F1"), [(m, f["id"]) for m, f in rd.tracked("o/a", 5)])


if __name__ == "__main__":
    unittest.main()
