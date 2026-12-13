import json
import re
import unittest
from unittest import mock

import findings as fd
import pr_review as pr
from comment_format import slot_marker
import review_comments as rc
from test_pr_review import SHA, Base, stored

SHA2 = "1234567fedcba9876543"
SHA3 = "9999999aaaaaaa000000"


class FakeGitHub:
    """Issue comments that POST adds to and PATCH edits, like GitHub."""

    def __init__(self, comments=()):
        self.comments = [dict(c) for c in comments]
        self.writes = []

    def gh(self, path, accept=None):
        if path == "/user":
            return json.dumps({"login": "bot"}).encode()
        if "/issues/" in path:
            return json.dumps([dict(c, user={"login": c.get("login", "bot")}) for c in self.comments]).encode()
        if "/pulls/" in path and "/comments" in path:
            return b"[]"
        return json.dumps({"state": "open"}).encode()

    def gh_write(self, method, path, payload):
        self.writes.append((method, path))
        if method == "POST" and path.endswith("/comments"):
            cid = 100 + len(self.comments)
            self.comments.append({"id": cid, "body": payload["body"], "html_url": f"https://github.com/o/a/pull/1#issuecomment-{cid}"})
            return json.dumps({"id": cid, "html_url": self.comments[-1]["html_url"]}).encode()
        if method == "PATCH":
            c = next(c for c in self.comments if c["id"] == int(path.rsplit("/", 1)[1]))
            c["body"] = payload["body"]
            return json.dumps({"id": c["id"], "html_url": c["html_url"]}).encode()
        return json.dumps({"html_url": "", "id": 1}).encode()

    def post(self, sha, model="sonnet"):
        with mock.patch.object(pr, "gh", self.gh), mock.patch.object(pr, "gh_write", self.gh_write):
            return pr.post_review("o/a", 1, sha, model)


def save(sha, model="sonnet", **kw):
    pr.save_review("o/a", 1, sha, model, stored(model, 100, **kw))


def paged_gh(items, bot="bot"):
    def gh(path, accept=None):
        if path == "/user":
            return json.dumps({"login": bot}).encode()
        found = re.search(r"[?&]page=(\d+)", path)
        page = int(found.group(1)) if found else 1
        return json.dumps(items[(page - 1) * 100:page * 100]).encode()
    return gh


class Pagination(Base):
    def test_gh_pages_reads_every_page_and_refuses_a_cut_off_list(self):
        items = list(range(250))
        with mock.patch.object(pr, "gh", paged_gh(items)):
            self.assertEqual(pr.gh_pages("/repos/o/a/issues/1/comments"), items)
            self.assertEqual(pr.gh_pages("/repos/o/a/pulls?state=open"), items)
            with mock.patch.object(pr, "MAX_LIST_PAGES", 2):
                with self.assertRaises(pr.Incomplete):
                    pr.gh_pages("/repos/o/a/issues/1/comments")
            self.assertEqual(pr.gh_pages("/repos/o/a/issues/1/comments?x=1"), items)
        with mock.patch.object(pr, "gh", lambda path, accept=None: b'{"message": "no"}'):
            self.assertEqual(pr.gh_pages("/x"), [])

    def test_own_comments_and_marker_cleanup_reach_past_page_ten(self):
        mine = {"id": 5000, "user": {"login": "bot"}, "body": slot_marker("sonnet") + "\n### Automated review\n_Commit `1234567`_", "html_url": "u"}
        items = [{"id": i, "user": {"login": "someone"}, "body": "x"} for i in range(1100)] + [mine]
        with mock.patch.object(pr, "gh", paged_gh(items)):
            self.assertEqual([c["id"] for c in rc.own_comments("o/a", 1, "sonnet")], [5000])
        marker = pr.suggestion_marker("review", "sonnet", SHA)
        inline = [{"id": i, "user": {"login": "bot"}, "body": "old " + marker} for i in (7, 9)]
        items = inline[:1] + [{"id": 100 + i, "user": {"login": "someone"}, "body": "x"} for i in range(1100)] + inline[1:]
        deleted = []
        with mock.patch.object(pr, "gh", paged_gh(items)), mock.patch.object(pr, "gh_write", lambda method, path, payload: deleted.append((method, path))):
            pr.clear_suggestions("o/a", 1, pr.suggestion_ids("o/a", 1, marker))
        self.assertEqual(deleted, [("DELETE", "/repos/o/a/pulls/comments/7"), ("DELETE", "/repos/o/a/pulls/comments/9")])

    def test_the_command_comment_search_reaches_past_page_ten(self):
        import commands
        mine = {"id": 5000, "user": {"login": "bot"}, "body": "<!-- pr-review:ask:A -->\nanswer"}
        items = [{"id": i, "user": {"login": "someone"}, "body": "x"} for i in range(1100)] + [mine]
        with mock.patch.object(pr, "gh", paged_gh(items)), mock.patch.object(commands, "PR", pr):
            self.assertEqual(commands.find_comment("o/a", 1, "<!-- pr-review:ask:A -->")["id"], 5000)


class NeverOverwrite(Base):
    def setUp(self):
        super().setUp()
        pr.update_settings({"comment_style": "separate"})

    def test_second_commit_posts_a_new_follow_up_and_keeps_the_first(self):
        hub = FakeGitHub()
        save(SHA, text="Two problems.\n\n1. Null check missing in `a.py`.")
        first_url = hub.post(SHA)
        first_body = hub.comments[0]["body"]
        store, _ = fd.apply({"findings": [], "rounds": [], "next": 1}, {"previous": [], "new": [{"path": "a.py", "line": 3, "severity": "high", "title": "Null check missing"}]}, SHA, "medium", now=1)
        store, _ = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "The guard is there now."}], "new": []}, SHA2, "medium", now=2)
        fd.save("o/a", 1, "sonnet", store)
        save(SHA2, text="Looks good now. No new findings.", followup={"since": SHA, "new": []})
        second_url = hub.post(SHA2)
        self.assertEqual([w[0] for w in hub.writes], ["POST", "POST"])
        self.assertEqual(len(hub.comments), 2)
        self.assertNotEqual(first_url, second_url)
        self.assertEqual(hub.comments[0]["body"], first_body)
        body = hub.comments[1]["body"]
        self.assertTrue(body.startswith(slot_marker("sonnet") + "\n### Follow-up review (reviewer A)\n"))
        self.assertIn(f"_Commit `1234567`: changes since `abcdef1`, see the [previous review]({first_url}).", body)
        self.assertIn("Looks good now.", body)
        self.assertIn("**Fixed** in `1234567`: Null check missing", body)
        self.assertEqual(pr.load_review("o/a", 1, SHA2, "sonnet")["posted"]["url"], second_url)

    def test_edit_in_place_never_links_a_review_to_itself(self):
        hub = FakeGitHub()
        pr.update_settings({"edit_comment_in_place": True})
        save(SHA, text="First")
        first = hub.post(SHA)
        save(SHA2, text="Second", followup={"since": SHA, "new": []})
        self.assertEqual(hub.post(SHA2), first)
        body = hub.comments[0]["body"]
        self.assertEqual(len(hub.comments), 1)
        self.assertNotIn(first, body)
        self.assertNotIn("previous review", body)
        self.assertNotIn("kept as posted", body)
        self.assertIn("edited in place and replaces the earlier review", body)
        self.assertIn("changes since `abcdef1`", body)

    def test_edit_in_place_links_only_a_review_that_was_really_kept(self):
        hub = FakeGitHub()
        save(SHA, text="First")
        kept = hub.post(SHA)
        save(SHA2, text="Second")
        edited = hub.post(SHA2)
        pr.update_settings({"edit_comment_in_place": True})
        save(SHA3, text="Third")
        self.assertEqual(hub.post(SHA3), edited)
        self.assertEqual(len(hub.comments), 2)
        self.assertIn(f"[previous review]({kept})", hub.comments[1]["body"])
        self.assertNotIn(edited, hub.comments[1]["body"])
        self.assertIn("Third", hub.comments[1]["body"])

    def test_third_commit_links_to_the_review_it_follows(self):
        hub = FakeGitHub()
        save(SHA)
        hub.post(SHA)
        save(SHA2, text="Second", followup={"since": SHA, "new": []})
        second = hub.post(SHA2)
        save(SHA3, text="Third", followup={"since": SHA2, "new": []})
        hub.post(SHA3)
        self.assertEqual(len(hub.comments), 3)
        self.assertIn(f"changes since `1234567`, see the [previous review]({second})", hub.comments[2]["body"])
        self.assertIn("_Commit `abcdef1`_", hub.comments[0]["body"])
        self.assertIn("Second", hub.comments[1]["body"])

    def test_retry_with_the_same_body_does_not_post_twice(self):
        hub = FakeGitHub()
        save(SHA)
        url = hub.post(SHA)
        self.assertEqual(hub.post(SHA), url)
        self.assertEqual(len(hub.writes), 1)

    def test_rerun_on_the_same_commit_adds_a_comment(self):
        hub = FakeGitHub()
        save(SHA, text="First run")
        hub.post(SHA)
        save(SHA, text="Second run")
        hub.post(SHA)
        self.assertEqual([w[0] for w in hub.writes], ["POST", "POST"])
        self.assertIn("First run", hub.comments[0]["body"])

    def test_full_review_after_an_earlier_one_says_so(self):
        hub = FakeGitHub()
        save(SHA)
        url = hub.post(SHA)
        save(SHA2, text="Whole review again")
        hub.post(SHA2)
        body = hub.comments[1]["body"]
        self.assertIn("### Automated review (reviewer A)", body)
        self.assertIn(f"_Commit `1234567`. The [previous review]({url}) was of `abcdef1`._", body)

    def test_follow_up_without_a_posted_earlier_review(self):
        hub = FakeGitHub()
        save(SHA2, text="Only changes", followup={"since": SHA, "new": []})
        hub.post(SHA2)
        self.assertIn("changes since `abcdef1`, see the previous review.", hub.comments[0]["body"])

    def test_old_comments_without_a_commit_line_are_left_alone(self):
        hub = FakeGitHub([{"id": 7, "body": pr.MARKER + "\nold", "html_url": "https://github.com/o/a/pull/1#issuecomment-7"}])
        save(SHA)
        hub.post(SHA)
        self.assertEqual(hub.writes, [("POST", "/repos/o/a/issues/1/comments")])
        self.assertEqual(hub.comments[0]["body"], pr.MARKER + "\nold")

    def test_reviewers_follow_their_own_comments(self):
        hub = FakeGitHub()
        save(SHA, "sonnet")
        save(SHA, "opus")
        a = hub.post(SHA, "sonnet")
        b = hub.post(SHA, "opus")
        save(SHA2, "opus", followup={"since": SHA, "new": []})
        hub.post(SHA2, "opus")
        self.assertIn(f"[previous review]({b})", hub.comments[2]["body"])
        self.assertNotIn(a, hub.comments[2]["body"])

    def test_edit_in_place_is_off_by_default_and_opt_in(self):
        self.assertFalse(pr.load_settings()["edit_comment_in_place"])
        pr.update_settings({"edit_comment_in_place": True})
        hub = FakeGitHub()
        save(SHA)
        hub.post(SHA)
        save(SHA2, text="Newer", followup={"since": SHA, "new": []})
        hub.post(SHA2)
        self.assertEqual([w[0] for w in hub.writes], ["POST", "PATCH"])
        self.assertEqual(len(hub.comments), 1)
        self.assertIn("Newer", hub.comments[0]["body"])
        with self.assertRaises(ValueError):
            pr.update_settings({"edit_comment_in_place": "yes"})

    def test_foreign_comment_is_never_followed(self):
        spoof = {"id": 5, "body": slot_marker("sonnet") + "\n### x\n_Commit `abcdef1`_", "login": "outsider", "html_url": "https://github.com/o/a/pull/1#issuecomment-5"}
        hub = FakeGitHub([spoof])
        save(SHA2, followup={"since": SHA, "new": []})
        hub.post(SHA2)
        self.assertNotIn("issuecomment-5", hub.comments[1]["body"])


class Helpers(unittest.TestCase):
    def test_link_only_takes_plain_https_urls(self):
        self.assertEqual(rc.link("https://github.com/o/a/pull/1#issuecomment-9"), "https://github.com/o/a/pull/1#issuecomment-9")
        for bad in ("http://github.com/o", "https://e.com/a) [x](https://evil", "javascript:alert(1)", "", None):
            self.assertEqual(rc.link(bad), "")

    def test_previous_and_context(self):
        rows = [{"sha": "abcdef1", "url": "u1"}, {"sha": "", "url": "u0"}, {"sha": "1234567", "url": "u2"}]
        self.assertEqual(rc.previous(rows, SHA3)["url"], "u2")
        self.assertEqual(rc.previous(rows, SHA3, SHA)["url"], "u1")
        self.assertIsNone(rc.previous(rows, SHA3, "fffffff"))
        self.assertIsNone(rc.previous(rows[:1], SHA))
        self.assertIsNone(rc.context(SHA, None, None))
        self.assertEqual(rc.context(SHA2, {"since": SHA}, None), {"followup": True, "since": "abcdef1", "url": ""})

    def test_follow_up_heading_comes_from_the_findings_round(self):
        store = {"findings": [], "rounds": [], "next": 1}
        store, _ = fd.apply(store, {"previous": [], "new": []}, SHA, "medium")
        self.assertEqual(fd.previous_sha(store, SHA2), SHA)


if __name__ == "__main__":
    unittest.main()
