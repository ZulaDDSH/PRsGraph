import io
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr


class Resp(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class ConditionalRequests(Base):
    def setUp(self):
        super().setUp()
        pr.ETAGS.clear()
        for p in (mock.patch.object(pr, "read_secret", lambda name: "tok" if name == "github-token" else ""),):
            p.start()
            self.addCleanup(p.stop)

    def test_an_unchanged_answer_is_read_from_the_cache_and_counted_free(self):
        seen = []

        def urlopen(req, timeout=0):
            seen.append(req.get_header("If-none-match"))
            if seen[-1] == '"v1"':
                raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {"X-RateLimit-Remaining": "4000", "X-RateLimit-Reset": "1"}, None)
            return Resp(b'{"a": 1}', {"ETag": '"v1"', "X-RateLimit-Remaining": "4001", "X-RateLimit-Reset": "1"})
        before = pr.STATS["cached"]
        with mock.patch.object(pr.urllib.request, "urlopen", urlopen):
            self.assertEqual(pr.gh("/repos/o/a/pulls/1"), b'{"a": 1}')
            self.assertEqual(pr.gh("/repos/o/a/pulls/1"), b'{"a": 1}')
        self.assertEqual(seen, [None, '"v1"'])
        self.assertEqual(pr.STATS["cached"], before + 1)
        self.assertEqual(pr.STATS["remaining"], 4000)

    def test_a_changed_answer_replaces_the_cache_and_writes_are_never_cached(self):
        answers = iter([Resp(b"old", {"ETag": '"v1"'}), Resp(b"new", {"ETag": '"v2"'})])
        with mock.patch.object(pr.urllib.request, "urlopen", lambda req, timeout=0: next(answers)):
            pr.gh("/x")
            self.assertEqual(pr.gh("/x"), b"new")
        ident = "token:" + pr.hashlib.sha256(b"tok").hexdigest()[:16]
        self.assertEqual(pr.ETAGS[(ident, "/x", "application/vnd.github+json")][1], b"new")
        with mock.patch.object(pr.urllib.request, "urlopen", lambda req, timeout=0: Resp(b"{}", {"ETag": '"w"'})):
            pr.gh_write("POST", "/y", {"a": 1})
        self.assertNotIn((ident, "/y", "application/vnd.github+json"), pr.ETAGS)

    def test_other_errors_still_raise(self):
        def urlopen(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {}, None)
        with mock.patch.object(pr.urllib.request, "urlopen", urlopen), self.assertRaises(urllib.error.HTTPError):
            pr.gh("/z")

    def test_cached_response_is_not_reused_by_another_credential(self):
        token = ["one"]
        seen = []
        def get(req, timeout=0):
            seen.append((req.get_header("Authorization"), req.get_header("If-none-match")))
            return Resp(token[0].encode(), {"ETag": '"same"'})
        with mock.patch.object(pr, "read_secret", side_effect=lambda name: token[0] if name == "github-token" else ""), \
                mock.patch.object(pr.urllib.request, "urlopen", get):
            self.assertEqual(pr.gh("/x"), b"one")
            token[0] = "two"
            self.assertEqual(pr.gh("/x"), b"two")
        self.assertEqual([headers[1] for headers in seen], [None, None])

    def test_get_retries_on_incomplete_read(self):
        import http.client
        calls = [0]
        def flaky(req, timeout=0):
            calls[0] += 1
            if calls[0] < 3:
                raise http.client.IncompleteRead(b"partial")
            return Resp(b'{"ok": true}', {})
        with mock.patch.object(pr.urllib.request, "urlopen", flaky), \
                mock.patch.object(pr.time, "sleep") as slept:
            self.assertEqual(pr.gh("/flaky"), b'{"ok": true}')
        self.assertEqual(calls[0], 3)
        self.assertEqual(slept.call_count, 2)

    def test_fetch_diff_falls_back_to_files_on_incomplete_read(self):
        import http.client, reviewer
        def fake_gh(path, accept="application/vnd.github+json"):
            if accept == "application/vnd.github.diff":
                raise http.client.IncompleteRead(b"partial")
            return b'[{"filename": "a.py", "status": "modified", "patch": "@@ -1 +1 @@\\n-x\\n+y"}]'
        with mock.patch.object(pr, "gh", side_effect=fake_gh):
            diff = reviewer.fetch_diff("o/r", 7, expected=1)
        self.assertIn("diff --git a/a.py b/a.py", diff)
        self.assertIn("+y", diff)


if __name__ == "__main__":
    unittest.main()
