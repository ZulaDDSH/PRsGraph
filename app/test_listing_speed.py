import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer
from unittest import mock

import test_pr_review as tp  # sets REPOS before pr_review is imported
import pr_review as pr


def page(numbers, more=False, cursor=None):
    return {"repository": {"pullRequests": {"nodes": [{"number": n} for n in numbers], "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}


class GraphqlReads(tp.Base):
    def rows(self, pages):
        with mock.patch.object(pr, "gh_graphql", side_effect=pages) as gql, mock.patch.object(pr, "pull_row", side_effect=lambda repo, node: node), \
                mock.patch.object(pr, "remember"):
            rows = pr.graphql_pulls("o/a", 1)
        return [r["number"] for r in rows], gql.call_count

    def test_a_list_that_fits_one_page_is_read_once(self):
        self.assertEqual(self.rows([page(range(1, 19))]), (list(range(1, 19)), 1))

    def test_a_list_over_several_pages_is_still_read_twice(self):
        pages = [page(range(1, 51), True, "n"), page(range(51, 61)), page(range(1, 51), True, "n"), page(range(51, 61))]
        self.assertEqual(self.rows(pages), (list(range(1, 61)), 4))


class ParallelListing(tp.Base):
    def test_repositories_are_listed_at_the_same_time(self):
        repos = ["o/a", "o/b", "o/c"]
        gate = threading.Barrier(len(repos), timeout=5)

        def listing(repo, now):
            gate.wait()
            return [{"repo": repo, "number": 1, "sha": "s"}]
        with mock.patch.object(pr, "REPOS", repos), mock.patch.object(pr, "list_repo", listing):
            rows = pr.open_prs(force=True)
        self.assertEqual(sorted(r["repo"] for r in rows), repos)


class StateFromCache(tp.Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "REPOS", ["o/a"])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.listed = []

    def slow_listing(self, repo, now):
        self.listed.append(repo)
        self.release.wait(10)
        return [{"repo": repo, "number": 2, "sha": "new", "title": "t"}]

    def state(self, path="/review/api/state"):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        conn.request("GET", path, headers={"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": "nomad"})
        t = time.time()
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read()), time.time() - t

    def test_an_old_list_is_shown_at_once_and_refreshed_in_the_background(self):
        pr.PRS.update(at=time.time() - 3600, data=[{"repo": "o/a", "number": 1, "sha": "old", "title": "t"}])
        with mock.patch.object(pr, "list_repo", self.slow_listing), mock.patch.object(pr, "enrich", lambda prs, fresh=False: prs):
            code, body, took = self.state()
            self.assertEqual(code, 200)
            self.assertLess(took, 3)
            self.assertEqual([p["number"] for p in body["prs"]], [1])
            deadline = time.time() + 5
            while not self.listed and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(self.listed, ["o/a"])
            self.state()
            self.assertEqual(self.listed, ["o/a"], "a second request started another listing while one was running")
            self.release.set()
            deadline = time.time() + 5
            while pr.PRS["data"][0]["number"] != 2 and time.time() < deadline:
                time.sleep(0.02)
        self.assertEqual(pr.PRS["data"][0]["number"], 2)

    def test_the_first_request_waits_and_a_forced_refresh_runs_in_the_background(self):
        self.release.set()
        with mock.patch.object(pr, "list_repo", self.slow_listing), mock.patch.object(pr, "enrich", lambda prs, fresh=False: prs):
            pr.PRS.update(at=0, data=[])
            self.assertEqual([p["number"] for p in self.state()[1]["prs"]], [2])
            self.release.clear()
            pr.PRS.update(at=time.time(), data=[{"repo": "o/a", "number": 1, "sha": "old", "title": "t"}])
            code, body, took = self.state("/review/api/state?refresh=1")
            self.assertEqual(code, 200)
            self.assertLess(took, 3)
            self.assertTrue(body.get("refreshing"))
            self.assertEqual([p["number"] for p in body["prs"]], [1])
            self.release.set()
            deadline = time.time() + 5
            while pr.PRS["data"][0]["number"] != 2 and time.time() < deadline:
                time.sleep(0.02)
        self.assertEqual(pr.PRS["data"][0]["number"], 2)
