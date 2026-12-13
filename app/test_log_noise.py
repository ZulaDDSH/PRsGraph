import unittest
from unittest import mock

from test_pr_review import Base
import pr_review as pr
import review_comments
import reviewer


def comment(cid, login, body):
    return {"id": cid, "user": {"login": login}, "body": body, "html_url": f"https://github.com/o/a/pull/1#issuecomment-{cid}", "created_at": "2026-11-29T00:00:00Z"}


class ServerComments(unittest.TestCase):
    def read(self, items):
        with mock.patch.object(pr, "gh_pages", lambda path: items), mock.patch.object(pr, "bot_login", lambda: "app[bot]"), mock.patch.object(pr, "legacy_login", lambda: "owner"):
            return [c["id"] for c in review_comments.bot_comments("o/a", 1)]

    def test_what_the_personal_account_wrote_without_a_server_marker_is_a_persons(self):
        items = [comment(1, "app[bot]", "<!-- pr-review:board -->\nboard"), comment(2, "owner", "<!-- pr-review:A -->\n### Automated review"),
                 comment(3, "owner", "A-F1: DISPROVED, checked the call site"), comment(4, "owner", "looks fine to me"), comment(5, "dev", "<!-- pr-review:A --> quoted")]
        self.assertEqual(self.read(items), [1, 2])

    def test_disproval_comments_are_not_review_comments(self):
        items = [comment(1, "app[bot]", "<!-- pr-review-disproval by=dev -->\nA-F1: DISPROVED"), comment(2, "owner", "<!-- pr-review-disproval by=owner -->\nA-F2: DISPROVED"),
                 comment(3, "app[bot]", "<!-- pr-review:ask:A -->\nanswer")]
        self.assertEqual(self.read(items), [3])


class Handled(Base):
    def levels(self, run):
        with mock.patch.object(pr.errorlog, "record") as record:
            result = run()
        return result, [c.kwargs["level"] for c in record.call_args_list]

    def test_a_graphql_listing_that_falls_back_to_rest_is_a_warning(self):
        pr.GQL_DOWN.clear()
        self.addCleanup(pr.GQL_DOWN.clear)
        with mock.patch.object(pr, "graphql_pulls", mock.Mock(side_effect=ValueError("the open pull requests of o/a kept changing while they were read"))), \
                mock.patch.object(pr, "repo_pulls", lambda repo: []):
            rows, levels = self.levels(lambda: pr.list_repo("o/a", 1000.0))
        self.assertEqual((rows, levels), ([], ["warning"]))

    def test_a_diff_since_the_last_review_that_cannot_be_read_is_a_warning(self):
        def too_big(path, accept=None):
            raise ValueError("GitHub answered /repos/o/a/compare/x...y with more than 25 MB")
        with mock.patch.object(pr, "gh", too_big):
            diff, levels = self.levels(lambda: reviewer.compare_diff("o/a", "a" * 40, "b" * 40))
            own, own_levels = self.levels(lambda: reviewer.own_commits_only("o/a", "a" * 40, "b" * 40))
        self.assertEqual((diff, levels, own, own_levels), (None, ["warning"], False, ["warning"]))


if __name__ == "__main__":
    unittest.main()
