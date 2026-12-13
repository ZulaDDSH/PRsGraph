import json
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import disproval as dp
import findings as fd
import learning as lr
import mcp_core
import mcp_review
import pr_review as pr

A = "a" * 40


def tracked(items, number=5, model="sonnet", repo="o/a"):
    store, _ = fd.apply({"findings": [], "rounds": [], "next": 1}, {"previous": [], "new": items}, A, "low", now=1)
    fd.save(repo, number, model, store)
    return store


def finding(title="Retry loop never gives up", path="src/net/client.py", line=12, severity="medium", kind="reliability"):
    return {"path": path, "line": line, "severity": severity, "kind": kind, "title": title}


class Setup(Base):
    def setUp(self):
        super().setUp()
        self.comments = []
        self.perms = {"alice": "write", "boss": "admin", "mallory": "read"}

        def gh(path, accept=None):
            if "/collaborators/" in path:
                login = path.split("/collaborators/")[1].split("/")[0]
                return json.dumps({"permission": self.perms.get(login, "read")}).encode()
            if "/contents/" in path:
                text = "\n".join(f"line {n}" for n in range(1, 30))
                return json.dumps({"encoding": "base64", "size": len(text), "content": __import__("base64").b64encode(text.encode()).decode()}).encode()
            raise AssertionError(path)

        def gh_write(method, path, payload, *rest, **kw):
            self.comments.append((path, payload["body"]))
            return json.dumps({"html_url": f"https://github.com/o/a/pull/5#issuecomment-{len(self.comments)}", "id": len(self.comments)})
        for p in (mock.patch.object(pr, "REPOS", ["o/a", "o/b"]), mock.patch.object(pr, "SETTINGS_OWNERS", {"boss"}),
                  mock.patch.object(pr, "ALLOWED_USERS", {"boss"}), mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write),
                  mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}), mock.patch.object(pr.ready, "soon"),
                  mock.patch.object(pr.pacing, "force"), mock.patch.object(pr.checklist, "sync"),
                  mock.patch.object(pr.access, "author", lambda repo, number: "dev")):
            p.start()
            self.addCleanup(p.stop)

    def act(self, action="teach", user="alice", **extra):
        body = dict({"repo": "o/a", "number": 5, "model": "sonnet", "id": "F1", "action": action, "_user": user}, **extra)
        return dp.act(body)

    def lessons(self):
        return [i for i in lr.load()["items"] if i["source"] == "disproval"]


class Teach(Setup):
    def test_a_developer_disproval_posts_the_reply_and_saves_a_scoped_learning(self):
        tracked([finding()])
        out = self.act(reason="Retries are bounded by the caller's deadline.")
        self.assertEqual(out["lesson_status"], "active")
        self.assertEqual(len(self.comments), 1)
        self.assertIn("A-F1: DISPROVED", self.comments[0][1])
        [item] = self.lessons()
        d = item["disproval"]
        self.assertEqual((d["scope"], d["repo"], d["pr"], d["finding"], d["by"], d["bot_comment"]), ("repo", "o/a", 5, "F1", "alice", "A-F1"))
        self.assertEqual(item["paths"], ["src/net/**"])
        self.assertEqual(d["comment_url"], "https://github.com/o/a/pull/5#issuecomment-1")
        self.assertIn("line 12", d["snippet"]["text"])
        self.assertIn("Retries are bounded", item["text"])

    def test_teaching_again_about_the_same_finding_updates_one_learning(self):
        tracked([finding()])
        self.act(reason="Retries are bounded by the caller's deadline.")
        self.act(reason="The caller cancels the loop on shutdown.", scope="pr", glob="")
        [item] = self.lessons()
        self.assertEqual((item["disproval"]["scope"], item["paths"]), ("pr", []))
        self.assertIn("cancels the loop", item["text"])

    def test_a_short_reason_or_unknown_scope_is_refused(self):
        tracked([finding()])
        for extra in ({"reason": "no"}, {"reason": "A good enough reason", "scope": "world"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.act(**extra)
        self.assertEqual(self.lessons(), [])

    def test_someone_without_write_access_is_refused(self):
        tracked([finding()])
        with self.assertRaises(ValueError):
            self.act(user="mallory", reason="This is fine, trust me.")
        self.assertEqual((self.comments, self.lessons()), ([], []))

    def test_org_wide_or_protected_learnings_from_a_developer_wait_for_the_owner(self):
        tracked([finding(), finding("SQL built from user input", kind="security", severity="high", path="src/db/q.py")])
        self.assertEqual(self.act(reason="Only used by the admin CLI.", scope="org")["lesson_status"], "candidate")
        self.assertEqual(self.act(id="F2", reason="The input is an enum value, never user text.")["lesson_status"], "candidate")
        self.assertEqual(self.act(user="boss", id="F2", reason="The input is an enum value, never user text.", scope="org")["lesson_status"], "active")

    def test_an_agent_may_only_teach_or_ask_the_fix_check_and_its_learning_waits_without_a_comment(self):
        tracked([finding()])
        with self.assertRaises(ValueError):
            self.act(action="dismiss", user="boss", agent="ci-bot")
        with mock.patch.object(pr.fixcheck, "active", lambda: True), mock.patch.object(pr.fixcheck, "current_head", lambda repo, n: "c" * 40), \
                mock.patch.object(pr.fixcheck, "soon", return_value=True) as soon:
            asked = self.act(action="resolve", user="boss", agent="ci-bot")
        soon.assert_called_once_with("o/a", 5, "c" * 40)
        self.assertEqual(asked["checking"], "c" * 40)
        self.assertEqual(fd.load("o/a", 5, "sonnet")["findings"][0]["status"], "open")
        out = self.act(user="boss", agent="ci-bot", reason="Retries are bounded by the caller's deadline.")
        self.assertEqual(out["lesson_status"], "candidate")
        self.assertEqual(self.comments, [])
        self.assertEqual(self.lessons()[0]["disproval"]["by"], "agent:ci-bot")


class Scope(Setup):
    def item(self, scope, repo="o/a", pr_number=5):
        return {"source": "disproval", "status": "active", "disproval": {"scope": scope, "repo": repo, "pr": pr_number}}

    def test_only_repository_and_org_learnings_reach_the_prompt_and_only_where_they_apply(self):
        self.assertFalse(dp.reaches_prompt(self.item("pr"), "o/a"))
        self.assertTrue(dp.reaches_prompt(self.item("repo"), "o/a"))
        self.assertFalse(dp.reaches_prompt(self.item("repo"), "o/b"))
        self.assertTrue(dp.reaches_prompt(self.item("org"), "o/b"))

    def test_a_repository_learning_goes_into_that_repository_guidance(self):
        tracked([finding()])
        self.act(reason="Retries are bounded by the caller's deadline.")
        with mock.patch.object(lr, "fetch_rules", lambda repo: ""):
            self.assertIn("Retries are bounded", lr.guidance("o/a", ["src/net/client.py"]))
            self.assertNotIn("Retries are bounded", lr.guidance("o/b", ["src/net/client.py"]))
            self.assertNotIn("Retries are bounded", lr.guidance("o/a", ["docs/readme.md"]))


class Filter(Setup):
    def setUp(self):
        super().setUp()
        tracked([finding(), finding("SQL built from user input", kind="security", severity="medium", path="src/db/q.py")])

    def held(self, item, repo="o/a", number=6):
        return dp.screen([item], repo, number)

    def test_a_matching_new_finding_is_held_back_and_others_are_not(self):
        self.act(reason="Retries are bounded by the caller's deadline.")
        self.assertTrue(self.held(finding("Retry loop never gives up!", path="src/net/other.py")))
        self.assertFalse(self.held(finding("Unbounded retry loop", path="src/ui/view.py")))
        self.assertFalse(self.held(finding("Retry loop never gives up", kind="performance")))
        self.assertFalse(self.held(finding(), repo="o/b"))

    def test_a_pull_request_learning_holds_back_only_on_that_pull_request(self):
        self.act(reason="Retries are bounded by the caller's deadline.", scope="pr")
        self.assertTrue(self.held(finding(), number=5))
        self.assertFalse(self.held(finding(), number=6))

    def test_a_protected_finding_is_held_only_by_an_owner_approved_learning_up_to_its_severity(self):
        self.act(id="F2", reason="The input is an enum value, never user text.")
        security = finding("SQL built from user input", kind="security", path="src/db/q.py")
        self.assertFalse(self.held(security))
        lr.update_lesson(self.lessons()[0]["id"], "approve", "boss")
        self.assertTrue(self.held(security))
        self.assertFalse(self.held(dict(security, severity="high")))

    def test_a_disabled_learning_holds_nothing(self):
        self.act(reason="Retries are bounded by the caller's deadline.")
        lr.update_lesson(self.lessons()[0]["id"], "disable", "boss")
        self.assertFalse(self.held(finding()))


class Approval(Setup):
    def test_org_learnings_need_the_owner_and_never_an_agent_token(self):
        tracked([finding()])
        self.act(reason="Only used by the admin CLI.", scope="org")
        lid = self.lessons()[0]["id"]
        self.assertEqual(dp.approval_refusal(lid, "alice"), dp.NEEDS_OWNER)
        self.assertEqual(dp.approval_refusal(lid, "boss", "ci-bot"), dp.AGENT_APPROVAL)
        self.assertIsNone(dp.approval_refusal(lid, "boss"))
        self.assertEqual(lr.post_route({"action": "approve", "id": lid, "_user": "alice"})[0], 403)
        self.assertEqual(lr.post_route({"action": "approve", "id": lid, "_user": "boss"})[0], 200)
        self.assertEqual(self.lessons()[0]["status"], "active")

    def test_a_rejected_explanation_turns_its_learning_off(self):
        tracked([finding()])
        self.act(reason="Retries are bounded by the caller's deadline.")
        url = self.lessons()[0]["disproval"]["comment_url"]
        dp.after_check([(url, "upheld")])
        self.assertEqual(self.lessons()[0]["disproval"]["check"], "upheld")
        dp.after_check([(url, "rejected")])
        self.assertEqual(self.lessons()[0]["status"], "disabled")


class Dismiss(Setup):
    def test_a_one_off_dismissal_teaches_nothing(self):
        tracked([finding()])
        out = self.act(action="dismiss")
        self.assertEqual(out["status"], "dismissed")
        self.assertEqual(fd.load("o/a", 5, "sonnet")["findings"][0]["status"], "dismissed")
        self.assertEqual([i for i in lr.load()["items"] if i["evidence"]], [])

    def test_a_dashboard_dismissal_still_teaches(self):
        tracked([finding()])
        pr.handle_finding({"repo": "o/a", "number": 5, "model": "sonnet", "id": "F1", "status": "dismissed", "reason": "deliberate", "_user": "alice"})
        self.assertEqual(len([i for i in lr.load()["items"] if i["evidence"]]), 1)


class Resolve(Setup):
    def test_marking_fixed_asks_the_fix_check_and_never_closes_the_finding_itself(self):
        tracked([finding()])
        with mock.patch.object(pr.fixcheck, "active", lambda: True), mock.patch.object(pr.fixcheck, "current_head", lambda repo, n: "c" * 40), \
                mock.patch.object(pr.fixcheck, "soon", return_value=True) as soon:
            out = self.act(action="resolve")
        soon.assert_called_once_with("o/a", 5, "c" * 40)
        self.assertEqual(out["checking"], "c" * 40)
        f = fd.load("o/a", 5, "sonnet")["findings"][0]
        self.assertEqual(f["status"], "open")
        self.assertIn("alice says this is fixed", f["history"][-1]["note"])

    def ask(self, **changes):
        store = tracked([finding()])
        store["findings"][0].update(changes)
        fd.save("o/a", 5, "sonnet", store)
        with mock.patch.object(pr.fixcheck, "active", lambda: True), mock.patch.object(pr.fixcheck, "current_head", lambda repo, n: "c" * 40), \
                mock.patch.object(pr.fixcheck, "soon", return_value=True) as soon:
            return self.act(action="resolve"), soon, fd.load("o/a", 5, "sonnet")["findings"][0]

    def test_a_finding_resolved_only_by_the_reviewers_word_is_still_checked(self):
        for prior in ({}, {"sha": "c" * 40, "failures": {"c" * 40: 1}}, {"sha": "c" * 40, "failures": {"c" * 40: 0}}, {"sha": "c" * 40}):
            with self.subTest(prior=prior), mock.patch.object(pr.fixcheck, "state", lambda repo, n: prior):
                out, soon, f = self.ask(status="resolved")
                soon.assert_called_once_with("o/a", 5, "c" * 40)
                self.assertEqual(out["checking"], "c" * 40)
                self.assertEqual((f["status"], f.get("fixed"), f["resolve_requested"]), ("resolved", None, "c" * 40))

    def test_confirmed_dismissed_and_settled_findings_are_not_checked_again(self):
        for changes in ({"status": "resolved", "fixed": {"sha": A}}, {"status": "dismissed"}, {"status": "resolved", "explained": {"accepted": True}},
                        {"status": "open", "explained": {"accepted": True}}):
            with self.subTest(changes=changes):
                out, soon, _ = self.ask(**changes)
                soon.assert_not_called()
                self.assertEqual(out["note"], f"A-F1 is already {changes['status']}.")

    def test_without_the_board_a_resolved_finding_is_already_resolved(self):
        pr.update_settings({"comment_style": "separate"})
        self.addCleanup(pr.update_settings, {"comment_style": "board"})
        out, soon, _ = self.ask(status="resolved")
        soon.assert_not_called()
        self.assertEqual(out["note"], "A-F1 is already resolved.")

    def test_an_open_finding_already_checked_at_this_commit_is_not_checked_again(self):
        with mock.patch.object(pr.fixcheck, "state", lambda repo, n: {"sha": "c" * 40}):
            out, soon, _ = self.ask(status="open")
        soon.assert_not_called()
        self.assertEqual(out["checked"], "c" * 40)


class ReviewPage(Setup):
    def test_the_review_page_dismiss_is_one_off(self):
        tracked([finding()])
        pr.handle_finding({"repo": "o/a", "number": 5, "model": "sonnet", "id": "F1", "status": "dismissed", "reason": "not here", "one_off": True, "_user": "alice"})
        self.assertEqual(fd.load("o/a", 5, "sonnet")["findings"][0]["status"], "dismissed")
        self.assertEqual([i for i in lr.load()["items"] if i["evidence"]], [])

    def test_the_answer_carries_the_findings_so_the_page_redraws(self):
        tracked([finding()])
        code, out = dp.route({"repo": "o/a", "number": 5, "model": "sonnet", "id": "F1", "action": "teach", "_user": "alice",
                              "reason": "The caller retries, so giving up here is deliberate.", "scope": "pr"})
        self.assertEqual(code, 200)
        self.assertEqual([f["id"] for f in out["findings"]], ["F1"])
        self.assertTrue(out["note"].startswith("Learning L"))

    def test_open_findings_on_the_github_comment_link_to_the_review_page(self):
        tracked([finding()])
        f = fd.load("o/a", 5, "sonnet")["findings"][0]
        with mock.patch.dict("os.environ", {"DASHBOARD_URL": "https://review.example.com/review/"}):
            line = pr.board.open_line([("sonnet", f)], "o/a", 5)
        self.assertIn("[Dismiss, disprove or mark fixed](https://review.example.com/review/#review/o/a/5/sonnet/F1)", line)
        self.assertTrue(line.startswith("- [ ] **"))

    def test_no_link_without_a_plain_https_dashboard_address(self):
        tracked([finding()])
        f = fd.load("o/a", 5, "sonnet")["findings"][0]
        for value in ("", "http://review.example.com/review/", "https://x.example/a)(javascript:", "javascript:alert(1)"):
            with mock.patch.dict("os.environ", {"DASHBOARD_URL": value}):
                self.assertNotIn("](", pr.board.open_line([("sonnet", f)], "o/a", 5), value)


class Mcp(unittest.TestCase):
    def test_an_agent_token_marks_its_disproval_as_an_agent(self):
        sent = []
        with mock.patch.object(mcp_review, "api", lambda method, path, body=None: sent.append((path, body)) or {}), \
                mock.patch.object(mcp_core, "repo_arg", lambda value: value):
            token = mcp_core.CALLER.set("agent:ci-bot")
            try:
                mcp_review.disprove({"repo": "o/a", "number": 5, "model": "sonnet", "finding_id": "F1", "action": "teach", "reason": "bounded retries"})
            finally:
                mcp_core.CALLER.reset(token)
            mcp_review.disprove({"repo": "o/a", "number": 5, "model": "sonnet", "finding_id": "F1", "action": "dismiss"})
        self.assertEqual(sent[0][1]["agent"], "ci-bot")
        self.assertNotIn("agent", sent[1][1])


if __name__ == "__main__":
    unittest.main()
