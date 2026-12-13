import urllib.error
from unittest import mock

from test_pr_review import SHA, SUGG, Base, posting_gh, put
import pr_review as pr
import suggestions


class Reconcile(Base):
    def post(self, **kw):
        writes = []
        gh, gh_write = posting_gh(writes=writes, **kw)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            return pr.post_review("o/a", 1, SHA, "sonnet"), writes

    def old_set(self):
        marker = pr.suggestion_marker("review", "sonnet", SHA)
        return [{"id": 1, "body": "x\n" + marker}, {"id": 3, "body": "other"}]

    def wanted(self, **kw):
        marker = pr.suggestion_marker("review", "sonnet", SHA)
        body = suggestions.review_comment(SUGG[0], pr.sanitize_comment)["body"] + "\n" + marker
        return dict({"id": 1, "body": body, "path": "src/a.py", "line": 12, "start_line": 11}, **kw)

    def kinds(self, writes):
        return [(w[0], w[1]) for w in writes if "/pulls/" in w[1]]

    def test_a_rerun_with_the_same_suggestions_changes_nothing_in_the_conversation(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        _, writes = self.post(review_comments=[self.wanted()])
        self.assertEqual(self.kinds(writes), [])

    def test_a_suggestion_the_bot_ticked_as_fixed_is_left_as_it_is(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        ticked = self.wanted()
        ticked["body"] = ticked["body"].replace(suggestions.FIXED_OPEN, suggestions.FIXED_DONE)
        _, writes = self.post(review_comments=[ticked])
        self.assertEqual(self.kinds(writes), [])

    def test_a_suggestion_at_the_same_place_with_a_new_note_is_edited_in_place_without_a_new_review(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        old = "Old note\n\n```suggestion\n    y = 4\n```\n" + pr.suggestion_marker("review", "sonnet", SHA)
        _, writes = self.post(review_comments=[self.wanted(body=old)])
        self.assertEqual(self.kinds(writes), [("PATCH", "/repos/o/a/pulls/comments/1")])
        self.assertIn("Off by one.", writes[0][2]["body"])
        self.assertIn(pr.suggestion_marker("review", "sonnet", SHA), writes[0][2]["body"])

    def test_only_a_new_suggestion_goes_into_a_new_review_and_a_stale_one_is_deleted_after_it(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        stale = self.wanted(id=2, line=40, start_line=None)
        _, writes = self.post(review_comments=[stale])
        self.assertEqual(self.kinds(writes), [("POST", "/repos/o/a/pulls/1/reviews"), ("DELETE", "/repos/o/a/pulls/comments/2")])
        self.assertEqual(len(writes[0][2]["comments"]), 1)

    def test_the_old_accounts_comment_is_edited_with_its_token(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        old = dict(self.wanted(body="old\n" + pr.suggestion_marker("review", "sonnet", SHA)), login="nomad")
        gh, gh_write = posting_gh(review_comments=[old], writes=[])
        calls = []

        def write(method, path, payload, **kw):
            calls.append((method, path, kw))
            return gh_write(method, path, payload)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", write), mock.patch.object(pr, "legacy_login", lambda: "nomad"), \
                mock.patch.object(pr, "bot_login", lambda: "bot"):
            pr.post_suggestions("o/a", 1, SHA, "sonnet", SUGG)
        self.assertEqual(calls, [("PATCH", "/repos/o/a/pulls/comments/1", {"as_legacy": True})])

    def test_old_set_is_deleted_only_after_the_replacement_is_accepted(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        _, writes = self.post(review_comments=self.old_set())
        self.assertEqual([(w[0], w[1]) for w in writes], [("POST", "/repos/o/a/pulls/1/reviews"), ("DELETE", "/repos/o/a/pulls/comments/1"),
                                                          ("POST", "/repos/o/a/issues/1/comments")])

    def test_failed_replacement_keeps_the_old_set(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        _, writes = self.post(review_comments=self.old_set(), fail_review=True)
        self.assertEqual([(w[0], w[1]) for w in writes], [("POST", "/repos/o/a/issues/1/comments")])

    def test_no_new_suggestions_retires_the_old_set(self):
        put("sonnet", 100, text="No fix", suggestions=[])
        _, writes = self.post(review_comments=self.old_set())
        self.assertEqual([(w[0], w[1]) for w in writes], [("DELETE", "/repos/o/a/pulls/comments/1"), ("POST", "/repos/o/a/issues/1/comments")])

    def test_unanchored_only_suggestions_retire_the_old_set(self):
        put("sonnet", 100, text="Fix first", suggestions=[SUGG[1]])
        _, writes = self.post(review_comments=self.old_set())
        self.assertEqual([w[1] for w in writes], ["/repos/o/a/pulls/comments/1", "/repos/o/a/issues/1/comments"])

    def test_setting_off_retires_the_old_set(self):
        pr.update_settings({"inline_suggestions": False})
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        _, writes = self.post(review_comments=self.old_set())
        self.assertEqual([w[1] for w in writes], ["/repos/o/a/pulls/comments/1", "/repos/o/a/issues/1/comments"])

    def test_failing_to_remove_the_old_set_keeps_the_new_one_inline(self):
        gh, gh_write = posting_gh(review_comments=self.old_set(), writes=[])

        def write(method, path, payload):
            if method == "DELETE":
                raise urllib.error.URLError("denied")
            return gh_write(method, path, payload)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", write):
            inline, error = pr.post_suggestions("o/a", 1, SHA, "sonnet", SUGG)
        self.assertEqual((len(inline), error), (1, None))
