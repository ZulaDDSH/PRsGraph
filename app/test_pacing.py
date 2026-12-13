import hashlib
import hmac
import http.client
import io
import json
import threading
import time
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from unittest import mock

from test_pr_review import Base, fake_gh, pull  # sets REPOS before pr_review is imported
import pr_review as pr
import blocking as bl
import commands
import pacing
import usage
import webhook
import test_blocking as tb
from test_learning import tracked, finding

NOW = 1_800_000_000.0
SECRET = "hook-secret"


def rollup(*contexts, more=False):
    return {"contexts": {"pageInfo": {"hasNextPage": more}, "nodes": list(contexts)}}


def run(name, status="COMPLETED", conclusion="SUCCESS"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


def status(context, state, description=None):
    return {"__typename": "StatusContext", "context": context, "state": state, "description": description}


def node(number, sha="s%d", ci=None, **extra):
    sha = sha % number if "%d" in sha else sha
    ci = rollup(run("build")) if ci is None else ci
    return dict({
        "number": number, "title": "t", "url": "http://x", "isDraft": False, "body": "A description that is long enough", "updatedAt": "2026-01-01T00:00:00Z",
        "headRefName": "b", "baseRefName": "main", "headRefOid": sha, "baseRefOid": "base1", "mergeStateStatus": "CLEAN", "additions": 5, "deletions": 2,
        "changedFiles": 3, "author": {"login": "u"}, "labels": {"nodes": [{"name": "bug", "color": "d73a4a"}]}, "comments": {"totalCount": 4},
        "reviewThreads": {"totalCount": 1}, "commits": {"totalCount": 2},
        "latest": {"nodes": [{"commit": {"oid": sha, "committedDate": "2026-01-01T00:00:00Z", "author": {"name": "N", "user": {"login": "dev"}},
                                          "checkSuites": {"totalCount": 0}, "statusCheckRollup": ci}}]}}, **extra)


def graphql(*pages):
    """A gh_graphql stand-in that answers each query with the next (nodes, has_next_page) and records the variables."""
    seen, answers = [], iter(pages * 2)

    def call(query, variables):
        seen.append(variables)
        nodes, more = next(answers)
        return {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": more, "endCursor": "c"}, "nodes": nodes}}}
    call.seen = seen
    return call


def forbidden(*a, **k):
    raise AssertionError("must not be called")


def sign(body, key=SECRET):
    return "sha256=" + hmac.new(key.encode(), body, hashlib.sha256).hexdigest()


class Resp(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Clean(Base):
    token = ""

    def setUp(self):
        super().setUp()
        pacing.CALLS.clear()
        pacing.SEEN.clear()
        pacing.FORCED.clear()
        pacing.HOOK["at"] = 0.0
        pr.QUOTA.clear()
        pr.QUOTAS.clear()
        pr.BLOCKS.clear()
        pr.ETAGS.clear()
        pr.GQL_DOWN.clear()
        pr.PRS["retry_at"] = 0
        pr.PRS.update(retry={}, limited=set())
        pr.BLOCK.update({"until": 0.0, "graphql": 0.0})
        for p in (mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "read_secret", lambda name: self.token if name == "github-token" else ""),
                  mock.patch.object(pr.urllib.request, "urlopen", forbidden)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: (pr.PRS.update(retry_at=0, retry={}, limited=set()), pr.QUOTA.clear(), pr.BLOCK.update({"until": 0.0, "graphql": 0.0}), pacing.CALLS.clear(), pacing.HOOK.update(at=0.0)))

    def quota(self, remaining, limit=5000, resource="core", reset=None):
        pr.QUOTA[resource] = {"limit": limit, "remaining": remaining, "reset": reset or time.time() + 1800}


class Counters(Clean):
    token = "tok"

    def test_family_replaces_repository_numbers_commits_and_paths(self):
        cases = {
            ("GET", "/repos/o/a/pulls/12/comments?per_page=100&page=2"): "GET /repos/:o/:r/pulls/:n/comments",
            ("GET", "/repos/o/a/commits/0123456789abcdef0123456789abcdef01234567/check-runs?per_page=100"): "GET /repos/:o/:r/commits/:sha/check-runs",
            ("GET", "/repos/o/a/issues/comments/1234567890"): "GET /repos/:o/:r/issues/comments/:n",
            ("PATCH", "/repos/o/a/issues/comments/55"): "PATCH /repos/:o/:r/issues/comments/:n",
            ("GET", "/repos/o/a/compare/abcdef1...fedcba2"): "GET /repos/:o/:r/compare/:range",
            ("GET", "/repos/o/a/contents/docs/a.md?ref=main"): "GET /repos/:o/:r/contents/:path",
            ("GET", "/repos/o/a"): "GET /repos/:o/:r",
            ("POST", "/graphql"): "POST /graphql",
            ("GET", "/user"): "GET /user",
        }
        for (method, path), want in cases.items():
            self.assertEqual(pacing.family(method, path), want)

    def test_calls_are_counted_by_family_and_not_modified_answers_are_free(self):
        def urlopen(req, timeout=0):
            if req.get_header("If-none-match") == '"v1"':
                raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {"X-RateLimit-Remaining": "4000", "X-RateLimit-Reset": "1"}, None)
            return Resp(b"{}", {"ETag": '"v1"', "X-RateLimit-Remaining": "4001", "X-RateLimit-Reset": "1"})
        with mock.patch.object(pr.urllib.request, "urlopen", urlopen):
            pr.gh("/repos/o/a/pulls/1")
            pr.gh("/repos/o/a/pulls/1")
            pr.gh("/repos/o/a/pulls/2")
            pr.gh_write("POST", "/repos/o/a/statuses/abcdef123456", {})
        rows = {r["family"]: (r["calls"], r["free"]) for r in pacing.calls_by_family()}
        self.assertEqual(rows, {"GET /repos/:o/:r/pulls/:n": (2, 1), "POST /repos/:o/:r/statuses/:sha": (1, 0)})

    def test_only_the_last_hour_is_counted(self):
        with mock.patch("time.time", lambda: NOW):
            pacing.record("GET", "/user", False, "core")
        self.assertEqual([r["calls"] for r in pacing.calls_by_family(NOW + 60)], [1])
        self.assertEqual(pacing.calls_by_family(NOW + 3601), [])
        with mock.patch("time.time", lambda: NOW + 4000):
            pacing.record("GET", "/user", False, "core")
        self.assertEqual(len(pacing.CALLS), 1)

    def test_quota_pools_are_kept_apart(self):
        def urlopen(req, timeout=0):
            pool = "graphql" if req.full_url.endswith("/graphql") else "core"
            return Resp(b'{"data": {"x": 1}}', {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "4990" if pool == "graphql" else "123",
                                                 "X-RateLimit-Reset": "2000000000", "X-RateLimit-Resource": pool})
        with mock.patch.object(pr.urllib.request, "urlopen", urlopen):
            pr.gh("/repos/o/a")
            pr.gh_graphql("query", {})
        self.assertEqual((pr.QUOTA["core"]["remaining"], pr.QUOTA["graphql"]["remaining"], pr.STATS["remaining"]), (123, 4990, 123))

    def test_usage_route_lists_github_calls_and_quota(self):
        pacing.record("GET", "/repos/o/a/pulls/3/comments?page=1", False, "core")
        pacing.record("GET", "/repos/o/a/pulls/4/comments?page=1", True, "core")
        self.quota(1200)
        readers = {"opencode": lambda: {"name": "OpenCode", "configured": False, "ok": False, "windows": []},
                   "claude": lambda: {"name": "Claude", "configured": False, "ok": False, "windows": []}}
        usage.CACHE.clear()
        with mock.patch.dict(usage.READERS, readers):
            code, body = usage.get_route("")
        github = body["github"]
        self.assertEqual(code, 200)
        self.assertEqual((github["calls"], github["free"], github["level"]), (1, 1, "saving"))
        self.assertEqual(github["families"], [{"family": "GET /repos/:o/:r/pulls/:n/comments", "resource": "core", "calls": 1, "free": 1}])
        self.assertEqual((github["pools"]["core"]["remaining"], github["pools"]["core"]["limit"]), (1200, 5000))


class GraphQLListing(Clean):
    token = "tok"

    def listing(self, gql, rest=forbidden, force=True):
        with mock.patch.object(pr, "gh_graphql", gql), mock.patch.object(pr, "gh", rest):
            return pr.open_prs(force=force)

    def test_stable_queries_list_every_pull_request_with_details_and_ci(self):
        gql = graphql(([node(1), node(2, ci=rollup(run("build", conclusion="FAILURE")))], False))
        rows = self.listing(gql)
        self.assertEqual(len(gql.seen), 1)
        self.assertEqual([(r["number"], r["sha"], r["base_sha"], r["comments"], r["threads"], r["author"]) for r in rows],
                         [(1, "s1", "base1", 4, 1, "u"), (2, "s2", "base1", 4, 1, "u")])
        self.assertEqual(rows[0]["labels"], [{"name": "bug", "color": "d73a4a"}])
        with mock.patch.object(pr, "gh", forbidden):
            out = pr.enrich(rows)
        self.assertEqual([(r["checks"], r["additions"], r["deletions"], r["changed_files"], r["commits"], r["pushed_by"]) for r in out],
                         [("success", 5, 2, 3, 2, "dev"), ("failure", 5, 2, 3, 2, "dev")])
        self.assertEqual((out[0]["open_tasks"], out[0]["empty_body"], out[0]["conflicts"]), (0, False, False))

    def test_description_and_merge_state_feed_the_gate_facts(self):
        rows = self.listing(graphql(([node(1, body="- [ ] one\n- [x] two\n- [ ] three but this is long", mergeStateStatus="DIRTY")], False)))
        with mock.patch.object(pr, "gh", forbidden):
            row = pr.enrich(rows)[0]
        self.assertEqual((row["open_tasks"], row["conflicts"]), (2, True))
        self.assertIn("it has merge conflicts", row["not_ready"])

    def test_the_query_is_balanced_and_asks_for_what_the_rows_need(self):
        query = pr.PULLS_QUERY
        self.assertEqual((query.count("{"), query.count("("), query.count("}"), query.count(")")), (query.count("}"), query.count(")"), query.count("{"), query.count("(")))
        for field in ("headRefOid", "baseRefOid", "mergeStateStatus", "statusCheckRollup", "reviewThreads", "comments { totalCount }", "isDraft", "updatedAt", "body", "changedFiles"):
            self.assertIn(field, query)

    def test_graphql_rollup_with_too_many_check_suites_is_not_cached_as_success(self):
        item = node(1, ci=rollup(run("build")))
        item["latest"]["nodes"][0]["commit"]["checkSuites"]["totalCount"] = 1001
        self.listing(graphql(([item], False)))
        self.assertEqual(pr.CHECKS[("o/a", "s1")][1], "unknown")

    def test_graphql_suite_boundary_and_missing_count_fallback(self):
        item = node(1, ci=rollup(run("build")))
        commit = item["latest"]["nodes"][0]["commit"]
        commit["checkSuites"]["totalCount"] = 1000
        self.listing(graphql(([item], False)))
        self.assertEqual(pr.CHECKS[("o/a", "s1")][1], "success")
        del commit["checkSuites"]
        rows = self.listing(graphql(([item], False)))
        self.assertNotIn(("o/a", "s1"), pr.CHECKS)
        with mock.patch.object(pr, "gh", fake_gh([pull(1)], runs=[{"status": "completed", "conclusion": "success"}])):
            self.assertEqual(pr.enrich(rows)[0]["checks"], "success")

    def test_pages_are_followed(self):
        gql = graphql(([node(1)], True), ([node(2)], False))
        rows = self.listing(gql)
        self.assertEqual([r["number"] for r in rows], [1, 2])
        self.assertEqual([v["after"] for v in gql.seen], [None, "c", None, "c"])

    def test_ci_state_is_read_like_the_rest_sources(self):
        cases = [
            ("success", rollup(run("a"), run("b", conclusion="SKIPPED"))),
            ("failure", rollup(run("a"), run("b", conclusion="TIMED_OUT"))),
            ("pending", rollup(run("a"), run("b", status="IN_PROGRESS", conclusion=None))),
            ("none", None),
            ("none", rollup()),
            ("success", rollup(status("ci/x", "SUCCESS"))),
            ("pending", rollup(status("ci/x", "PENDING"))),
            ("failure", rollup(status("ci/x", "ERROR"))),
            ("failure", rollup(status("ci/x", "SUCCESS"), run("a", conclusion="FAILURE"))),
            ("success", rollup(status("ci/x", "SUCCESS"), run("a"))),
        ]
        for want, ci in cases:
            self.assertEqual(pr.rollup_state(ci), want, ci)

    def test_an_export_waiting_for_a_base_merge_commit_is_not_running_ci(self):
        waiting = status("public-ci/export", "PENDING", "Waiting for a merge commit of the base branch")
        self.assertEqual(pr.rollup_state(rollup(run("a"), waiting)), "unknown")
        self.assertEqual(pr.rollup_state(rollup(run("a"), status("public-ci/export", "PENDING", "Running"))), "pending")
        self.assertIn("StatusContext { context state description }", pr.PULLS_QUERY)

    def test_our_own_statuses_never_make_ci_fail(self):
        own = rollup(status("pr-review/ready", "FAILURE"), status("pr-review/ready-to-merge", "FAILURE"), run("build"))
        self.assertEqual(pr.rollup_state(own), "success")
        self.assertEqual(pr.rollup_state(rollup(status("pr-review/ready", "FAILURE"))), "none")

    def test_a_second_page_of_contexts_leaves_ci_to_the_rest_sources(self):
        rows = self.listing(graphql(([node(1, ci=rollup(run("build"), more=True))], False)))
        self.assertNotIn(("o/a", "s1"), pr.CHECKS)
        calls = []
        with mock.patch.object(pr, "gh", fake_gh([pull(1)], runs=[{"status": "completed", "conclusion": "failure"}], calls=calls)):
            out = pr.enrich(rows)
        self.assertEqual(out[0]["checks"], "failure")
        self.assertTrue([c for c in calls if "/check-runs" in c])

    def test_a_graphql_failure_falls_back_to_rest_and_is_not_asked_again_for_five_minutes(self):
        asked = []

        def broken(query, variables):
            asked.append(1)
            raise ValueError("GitHub GraphQL error: boom")
        rest = fake_gh([pull(7)])
        self.assertEqual([r["number"] for r in self.listing(broken, rest)], [7])
        self.assertEqual([r["number"] for r in self.listing(broken, rest)], [7])
        self.assertEqual(len(asked), 1)
        pr.GQL_DOWN["o/a"] = time.time() - 1
        self.listing(broken, rest)
        self.assertEqual(len(asked), 2)

    def test_without_a_token_or_when_graphql_is_limited_the_rest_listing_is_used(self):
        for exc in (pr.Missing("no token"), pr.RateLimited("later", NOW)):
            def raising(query, variables, exc=exc):
                raise exc
            self.assertEqual([r["number"] for r in self.listing(raising, fake_gh([pull(3)]))], [3])
            self.assertEqual(pr.GQL_DOWN, {})

    def test_graphql_without_the_repository_falls_back(self):
        def empty(query, variables):
            return {"repository": None}
        self.assertEqual([r["number"] for r in self.listing(empty, fake_gh([pull(4)]))], [4])

    def test_core_limit_does_not_stop_graphql(self):
        ident = "token:" + pr.hashlib.sha256(self.token.encode()).hexdigest()[:16]
        pr.BLOCKS[(ident, "until")] = time.time() + 600
        pr.show_blocked(ident)
        rows = self.listing(graphql(([node(1)], False)))
        self.assertEqual([r["number"] for r in rows], [1])
        self.assertEqual(pr.PRS["errors"], {})
        with mock.patch.object(pr.urllib.request, "urlopen", lambda req, timeout=0: Resp(b'{"data": {"a": 1}}', {})):
            self.assertEqual(pr.gh_graphql("q", {}), {"a": 1})
            with self.assertRaises(pr.RateLimited):
                pr.gh("/repos/o/a")

    def test_a_graphql_rate_limit_answer_blocks_graphql_but_not_rest(self):
        body = json.dumps({"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}], "data": None}).encode()
        headers = {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + 900), "X-RateLimit-Resource": "graphql"}
        with mock.patch.object(pr.urllib.request, "urlopen", side_effect=lambda req, timeout=0: Resp(body, headers)) as opened:
            with self.assertRaises(pr.RateLimited):
                pr.gh_graphql("q", {})
            with self.assertRaises(pr.RateLimited):
                pr.gh_graphql("q", {})
        self.assertEqual(opened.call_count, 1)
        self.assertGreater(pr.BLOCK["graphql"], time.time())
        self.assertEqual(pr.BLOCK["until"], 0.0)

    def test_rest_listing_is_conditional_and_free_when_nothing_changed(self):
        seen = []

        def urlopen(req, timeout=0):
            seen.append(req.get_header("If-none-match"))
            if seen[-1]:
                raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {"X-RateLimit-Remaining": "4000", "X-RateLimit-Reset": "1"}, None)
            return Resp(json.dumps([pull(1)]).encode(), {"ETag": '"l1"', "X-RateLimit-Remaining": "4001", "X-RateLimit-Reset": "1"})
        with mock.patch.object(pr.urllib.request, "urlopen", urlopen):
            first, again = pr.repo_pulls("o/a"), pr.repo_pulls("o/a")
        self.assertEqual((seen, first == again), ([None, '"l1"', '"l1"', '"l1"'], True))
        self.assertEqual([(r["calls"], r["free"]) for r in pacing.calls_by_family()], [(1, 3)])


class WhileLimited(Clean):
    token = "tok"

    def test_a_limited_repository_keeps_its_last_rows_and_is_not_an_error(self):
        rows = [pr.pull_row("o/a", node(1))]
        stamp = time.time() - 500
        pr.PRS.update(at=stamp, data=rows, errors={})
        until = time.time() + 900

        def limited(repo, now):
            raise pr.RateLimited("later", until)
        with mock.patch.object(pr, "list_repo", limited):
            self.assertEqual(pr.open_prs(force=True), [dict(r, stale=True) for r in rows])
        self.assertEqual((pr.PRS["errors"], pr.PRS["retry"], pr.PRS["limited"], pr.PRS["at"], pr.repo_errors()), ({}, {"o/a": until}, {"o/a"}, stamp, ""))

    def test_a_refresh_while_blocked_does_not_call_github(self):
        rows = [pr.pull_row("o/a", node(1))]
        pr.PRS.update(at=0.0, data=rows, errors={}, retry={"o/a": time.time() + 900}, limited={"o/a"})
        stale = [dict(r, stale=True) for r in rows]
        with mock.patch.object(pr, "list_repo", forbidden):
            self.assertEqual(pr.open_prs(force=True), stale)
            self.assertEqual(pr.open_prs(), stale)
        self.assertEqual(pr.PRS["errors"], {})

    def test_with_no_rows_yet_a_limit_is_not_raised(self):
        pr.BLOCK["until"] = pr.BLOCK["graphql"] = time.time() + 900
        pr.BLOCKS[("*", "until")] = pr.BLOCKS[("*", "graphql")] = pr.BLOCK["until"]
        self.assertEqual(pr.open_prs(force=True), [])
        self.assertEqual(pr.PRS["errors"], {})

    def test_an_error_that_is_not_a_limit_still_counts(self):
        def down(repo, now):
            raise urllib.error.URLError("down")
        with mock.patch.object(pr, "list_repo", down), self.assertRaises(urllib.error.URLError):
            pr.open_prs(force=True)

    def test_the_notice_names_when_calls_resume(self):
        self.assertIsNone(pacing.notice())
        until = time.time() + 600
        pr.BLOCK["until"] = until
        self.assertEqual(pacing.notice(), {"until": until, "resource": "core", "reserved": False})
        pr.BLOCK["until"] = 0.0
        self.quota(300)
        notice = pacing.notice()
        self.assertEqual((notice["reserved"], notice["until"] == pr.QUOTA["core"]["reset"]), (True, True))

    def test_a_failed_ci_read_keeps_the_last_known_state(self):
        pr.CHECKS[("o/a", "s1")] = (0, "failure")

        def limited(path, accept=None):
            raise pr.RateLimited("later")
        with mock.patch.object(pr, "gh", limited):
            pr.fetch_checks({"repo": "o/a", "sha": "s1"})
            pr.fetch_checks({"repo": "o/a", "sha": "s9"})
        self.assertEqual((pr.CHECKS[("o/a", "s1")][1], pr.CHECKS[("o/a", "s9")][1]), ("failure", "unknown"))


class Served(Clean):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else SECRET if name == "github-webhook-secret" else "")
        patch.start()
        self.addCleanup(patch.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path):
        headers = {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": "nomad", "X-Requested-With": "pr-review"}
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request(method, path, None, headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())


class StateRoute(Served):
    def test_the_dashboard_shows_the_last_data_and_a_quota_notice_instead_of_an_error(self):
        pr.PRS.update(at=time.time(), data=[pr.pull_row("o/a", node(1))], errors={}, retry={"o/a": time.time() + 900}, limited={"o/a"})
        until = time.time() + 900
        pr.BLOCK.update(until=until, graphql=0.0)
        code, body = self.call("GET", "/review/api/state?refresh=1")
        self.assertEqual(code, 200)
        self.assertEqual([p["number"] for p in body["prs"]], [1])
        self.assertNotIn("error", body)
        self.assertEqual((body["rate_limit"]["until"], body["rate_limit"]["resource"]), (until, "core"))

    def test_there_is_no_notice_when_nothing_is_limited(self):
        pr.PRS.update(at=time.time(), data=[pr.pull_row("o/a", node(1))], errors={})
        with mock.patch.object(pr, "enrich", lambda prs: prs):
            self.assertNotIn("rate_limit", self.call("GET", "/review/api/state")[1])


class Pace(Clean):
    token = "tok"

    def test_the_level_follows_the_quota_left(self):
        for remaining, want, wait in ((4000, "normal", 120), (1500, "saving", 240), (1000, "saving", 240), (499, "critical", 480)):
            self.quota(remaining)
            self.assertEqual((pacing.level(), pacing.paced(120)), (want, wait), remaining)
        self.quota(10, reset=time.time() - 1)
        self.assertEqual(pacing.level(), "normal")
        pr.QUOTA.clear()
        self.assertEqual(pacing.level(), "normal")

    def test_the_smaller_pool_decides(self):
        self.quota(4900)
        self.quota(100, resource="graphql")
        self.assertEqual(pacing.level(), "critical")

    def test_webhooks_slow_the_polling_down_while_they_arrive(self):
        self.assertEqual(pacing.paced(120), 120)
        pacing.HOOK["at"] = time.time()
        self.assertEqual(pacing.paced(120), 360)

    def test_background_calls_leave_the_reserve_to_people(self):
        self.quota(400)
        reply = Resp(b"{}", {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "399", "X-RateLimit-Reset": "2000000000"})
        with mock.patch.object(pr.urllib.request, "urlopen", return_value=reply) as opened:
            with pacing.automated():
                with self.assertRaises(pr.RateLimited):
                    pr.gh("/repos/o/a/pulls/1")
            self.assertEqual(opened.call_count, 0)
            self.assertEqual(pr.gh("/repos/o/a/pulls/1"), b"{}")
            self.assertEqual(opened.call_count, 1)

    def test_the_flag_follows_the_thread_that_set_it(self):
        seen = []
        with pacing.automated():
            thread = threading.Thread(target=lambda: seen.append(pacing.is_automated()))
            thread.start()
            thread.join()
            self.assertTrue(pacing.is_automated())
        self.assertEqual((seen, pacing.is_automated()), ([False], False))

    def test_background_loops_share_one_reading_of_the_list_and_people_can_force_one(self):
        rows = [pr.pull_row("o/a", node(1))]
        calls = []

        def listing(repo, now):
            calls.append(1)
            return rows
        with mock.patch.object(pr, "list_repo", listing):
            pr.PRS.update(at=time.time() - 30, data=rows, errors={})
            with pacing.automated():
                pr.open_prs(force=True)
            self.assertEqual(calls, [])
            pr.PRS["at"] = time.time() - 10
            pr.open_prs()
            self.assertEqual(calls, [])
            pr.open_prs(force=True)
            self.assertEqual(len(calls), 1)
            pr.PRS["at"] = time.time() - 70
            with pacing.automated():
                pr.open_prs()
            self.assertEqual(len(calls), 2)

    def test_a_slower_pace_also_ages_the_list_and_the_caches(self):
        self.quota(1000)
        self.assertEqual(pacing.list_seconds(20), 40)
        with pacing.automated():
            self.assertEqual(pacing.list_seconds(20), 120)
        pr.CHECKS[("o/a", "s1")] = (time.time() - pr.CHECKS_CACHE_SECONDS - 1, "success")
        self.assertFalse(pr.checks_stale({"repo": "o/a", "sha": "s1"}))

    def test_auto_review_stops_when_only_forced_work_is_left(self):
        commands.install(pr)
        self.quota(100)
        with mock.patch.object(pr, "load_settings", lambda: {"auto_review": True}), mock.patch.object(pr, "open_prs", forbidden):
            self.assertEqual(commands.auto_cycle(), 0)


class Gating(Clean):
    ROW = {"repo": "o/a", "number": 5, "sha": "s1", "base_sha": "b1", "updated": "t1", "comments": 2, "threads": 1}

    def seen(self, row, loop="x"):
        token = pacing.claim(loop, row)
        if token:
            pacing.finish(loop, row, token)
        return bool(token)

    def test_a_pull_request_is_read_once_until_something_about_it_changes(self):
        self.assertTrue(self.seen(self.ROW))
        self.assertFalse(self.seen(self.ROW))
        for field, value in (("sha", "s2"), ("base_sha", "b2"), ("updated", "t2"), ("comments", 3), ("threads", 2)):
            row = dict(self.ROW, **{field: value})
            self.assertTrue(self.seen(row), field)
            self.assertFalse(self.seen(row), field)
        pr.CHECKS[("o/a", "s2")] = (0, "failure")
        self.assertTrue(self.seen(dict(self.ROW, sha="s2")))

    def test_each_loop_has_its_own_memory(self):
        self.assertTrue(self.seen(self.ROW, "a"))
        self.assertTrue(self.seen(self.ROW, "b"))
        self.assertFalse(self.seen(self.ROW, "a"))

    def test_a_review_or_a_dismissal_forces_the_next_look(self):
        self.seen(self.ROW)
        pacing.force("o/a", 5)
        self.assertTrue(self.seen(self.ROW))
        self.assertFalse(self.seen(self.ROW))
        pacing.force("o/a", 6)
        self.assertFalse(self.seen(self.ROW))

    def test_a_finished_review_forces_the_next_look(self):
        self.seen(self.ROW)
        pr.update_settings({"auto_post": False})
        with mock.patch.object(pr, "run_job", lambda *a: None), mock.patch.object(pr.ready, "refresh", lambda *a: None):
            pr.process_job(("o/a", 5, "s1", "sonnet", "low"))
        self.assertTrue(self.seen(self.ROW))

    def test_dismissing_a_finding_forces_the_next_look(self):
        tracked("o/a", 5, [finding("SQL built from user input", severity="high")])
        self.seen(self.ROW)
        with mock.patch.object(pr.ready, "soon", lambda *a: None):
            pr.handle_finding({"repo": "o/a", "number": 5, "model": "sonnet", "id": "F1", "status": "dismissed", "_user": "nomad"})
        self.assertTrue(self.seen(self.ROW))
        self.assertFalse(self.seen(self.ROW))

    def test_a_force_during_a_look_is_not_lost(self):
        token = pacing.claim("x", self.ROW)
        pacing.force("o/a", 5)
        pacing.finish("x", self.ROW, token)
        self.assertTrue(pacing.claim("x", self.ROW))

    def test_only_a_failed_look_is_repeated(self):
        self.assertTrue(pacing.claim("x", self.ROW))
        self.assertTrue(pacing.claim("x", self.ROW))

    def test_the_safety_net_looks_again_after_a_while_and_less_often_when_saving(self):
        self.seen(self.ROW)
        later = time.time() + pacing.RECHECK["normal"] + 1
        with mock.patch("time.time", lambda: later):
            self.assertTrue(pacing.claim("x", self.ROW))
        self.quota(1000, reset=time.time() + 10_000)
        with mock.patch("time.time", lambda: later):
            self.assertFalse(pacing.claim("x", self.ROW))
        much_later = time.time() + pacing.RECHECK["saving"] + 1
        with mock.patch("time.time", lambda: much_later):
            self.assertTrue(pacing.claim("x", self.ROW))

    def test_with_only_the_reserve_left_only_forced_work_goes_ahead(self):
        self.seen(self.ROW)
        self.quota(100, reset=time.time() + 10_000)
        self.assertFalse(pacing.claim("x", dict(self.ROW, updated="t9")))
        pacing.force("o/a", 5)
        self.assertTrue(pacing.claim("x", self.ROW))

    def merge_block(self, fake):
        saved = dict(pr.BOT)
        pr.BOT.clear()
        self.addCleanup(lambda: (pr.BOT.clear(), pr.BOT.update(saved)))
        bl.PUBLISHED.clear()
        tb.turn_on()
        tracked("o/a", 5, [finding("SQL built from user input", severity="high")])
        patches = (mock.patch.object(pr, "configured", lambda: {"github": True}), mock.patch.object(pr, "gh", fake.gh), mock.patch.object(pr, "gh_write", fake.gh_write))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_the_merge_block_reads_replies_only_when_the_pull_request_changed(self):
        fake = tb.FakeGitHub()
        reads, gh = [], fake.gh

        def counting(path, accept=None):
            if "/comments" in path:
                reads.append(path)
            return gh(path, accept)
        fake.gh = counting
        self.merge_block(fake)
        bl.cycle()
        first = len(reads)
        bl.cycle()
        bl.cycle()
        self.assertEqual((first > 0, len(reads)), (True, first))
        fake.updated = "later"
        bl.cycle()
        self.assertEqual(len(reads), first * 2)
        pacing.force("o/a", 5)
        bl.cycle()
        self.assertEqual(len(reads), first * 3)

    def test_a_failed_read_is_tried_again_next_cycle(self):
        fake = tb.FakeGitHub()
        gh, fail, reads = fake.gh, [True], []

        def flaky(path, accept=None):
            if "/issues/5/comments" in path:
                reads.append(path)
                if fail:
                    fail.pop()
                    raise pr.RateLimited("later")
            return gh(path, accept)
        fake.gh = flaky
        self.merge_block(fake)
        self.assertEqual(bl.cycle(), 1)
        self.assertEqual(len(reads), 1)
        bl.cycle()
        self.assertEqual(len(reads), 2)
        bl.cycle()
        self.assertEqual(len(reads), 2)

    def test_the_background_refresh_reads_only_what_changed(self):
        calls = []
        rows = [dict(pr.rest_row("o/a", pull(1)), updated="t1"), dict(pr.rest_row("o/a", pull(2)), updated="t1")]
        with mock.patch.object(pr, "gh", fake_gh([pull(1)], calls=calls)), pacing.automated():
            pr.enrich(rows)
            first = len(calls)
            pr.enrich(rows)
            self.assertEqual((first > 0, len(calls)), (True, first))
            pr.DETAILS[("o/a", 1, "s1")]["detail_at"] = 0
            pr.enrich(rows)
            self.assertEqual(len(calls), first)
            pr.enrich([dict(rows[0], updated="t2"), rows[1]])
            self.assertGreater(len(calls), first)

    def test_a_person_still_gets_what_has_expired(self):
        calls = []
        rows = [pr.rest_row("o/a", pull(1))]
        with mock.patch.object(pr, "gh", fake_gh([pull(1)], calls=calls)):
            pr.enrich(rows)
            first = len(calls)
            pr.DETAILS[("o/a", 1, "s1")]["detail_at"] = 0
            pr.enrich(rows)
        self.assertGreater(len(calls), first)


class Loops(Clean):
    def drive(self, loop, cycles, stops=2):
        ran, sleeps = [], []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= stops:
                raise KeyboardInterrupt

        def cycle(name):
            return lambda *a: ran.append((name, pacing.is_automated()))
        patches = [mock.patch.object(owner, name, cycle(name)) for owner, name in cycles] + [mock.patch("time.sleep", sleep), mock.patch.object(commands, "idle", sleep)]
        for p in patches:
            p.start()
        try:
            with self.assertRaises(KeyboardInterrupt):
                loop()
        finally:
            for p in patches:
                p.stop()
        return ran, sleeps

    def test_every_loop_runs_its_cycle_as_background_work_and_waits_longer_as_the_quota_drains(self):
        import gate
        import ready
        import outcomes
        cases = [(ready.loop, [(ready, "cycle")], ready.INTERVAL, 2), (bl.loop, [(bl, "cycle")], bl.INTERVAL, 2),
                 (gate.loop, [(gate, "publish_cycle"), (gate, "enforce_cycle")], gate.INTERVAL, 2), (commands.auto_loop, [(commands, "auto_cycle")], commands.AUTO_INTERVAL, 2),
                 (outcomes.loop, [(outcomes, "sweep")], outcomes.SWEEP_SECONDS, 3)]
        commands.install(pr)
        for loop, cycles, interval, stops in cases:
            ran, sleeps = self.drive(loop, cycles, stops)
            self.assertEqual(sleeps[-1 if stops == 3 else 0], interval, loop.__module__)
            self.assertTrue(ran and all(auto for _, auto in ran), (loop.__module__, ran))
            self.quota(100, reset=time.time() + 10_000)
            ran, sleeps = self.drive(loop, cycles, stops)
            self.assertEqual(sleeps[-1 if stops == 3 else 0], interval * 4, loop.__module__)
            pr.QUOTA.clear()


class Webhook(Clean):
    def setUp(self):
        super().setUp()
        self.secret, self.refreshed, self.reloads = SECRET, [], []
        pr.PRS.update(at=time.time(), data=[pr.pull_row("o/a", node(5, sha="aaaaaaa")), pr.pull_row("o/a", node(6, sha="bbbbbbb"))], errors={})
        for p in (mock.patch.object(pr, "read_secret", lambda name: self.secret if name == "github-webhook-secret" else ""),
                  mock.patch.object(webhook, "refresh", lambda pairs, reload_prs=True: (self.refreshed.append(pairs), self.reloads.append(reload_prs)))):
            p.start()
            self.addCleanup(p.stop)

    def send(self, event, payload, key=SECRET):
        body = json.dumps(payload).encode()
        out = webhook.receive({"X-GitHub-Event": event, "X-Hub-Signature-256": sign(body, key)}, body, len(body))
        for t in threading.enumerate():
            if t.name == "webhook-refresh":
                t.join(2)
        return out

    def test_the_receiver_is_off_without_a_secret_file(self):
        self.secret = ""
        self.assertEqual(self.send("ping", {})[0], 404)
        self.assertFalse(webhook.enabled())

    def test_short_secrets_disable_webhooks_with_actionable_configuration_error(self):
        for secret in ("a", "Z7q9v2x"):
            self.secret = secret
            self.assertFalse(webhook.enabled())
            code, result = self.send("ping", {}, key=secret)
            self.assertEqual(code, 503)
            self.assertEqual(result, {"error": "Webhooks disabled: set secrets/github-webhook-secret to at least 8 characters and update the GitHub webhook secret to match."})
            self.assertEqual((pacing.FORCED, pacing.HOOK["at"], self.refreshed), ({}, 0.0, []))
        self.secret = "Z7q9v2x8"
        self.assertTrue(webhook.enabled())
        self.assertEqual(self.send("ping", {}, key=self.secret), (200, {"ok": True}))

    def test_a_wrong_or_missing_signature_is_refused_and_marks_nothing(self):
        payload = {"repository": {"full_name": "o/a"}, "pull_request": {"number": 5}}
        self.assertEqual(self.send("pull_request", payload, key="other")[0], 401)
        body = json.dumps(payload).encode()
        self.assertEqual(webhook.receive({"X-GitHub-Event": "pull_request"}, body, len(body))[0], 401)
        self.assertEqual(webhook.receive({"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": sign(body + b" ")}, body, len(body))[0], 401)
        self.assertEqual((pacing.FORCED, pacing.HOOK["at"]), ({}, 0.0))

    def test_ping_is_answered_and_other_events_are_ignored(self):
        self.assertEqual(self.send("ping", {"zen": "x"}), (200, {"ok": True}))
        self.assertEqual(self.send("push", {"repository": {"full_name": "o/a"}})[0], 202)
        self.assertEqual(pacing.FORCED, {})

    def test_each_event_marks_just_its_own_pull_request(self):
        repo = {"full_name": "o/a"}
        cases = [("pull_request", {"repository": repo, "number": 5, "pull_request": {"number": 5}}, 5),
                 ("pull_request_review", {"repository": repo, "pull_request": {"number": 6}}, 6),
                 ("pull_request_review_comment", {"repository": repo, "pull_request": {"number": 5}}, 5),
                 ("issue_comment", {"repository": repo, "issue": {"number": 6, "pull_request": {}}}, 6),
                 ("check_suite", {"repository": repo, "check_suite": {"pull_requests": [{"number": 5}], "head_sha": "zzz"}}, 5),
                 ("check_run", {"repository": repo, "check_run": {"pull_requests": [], "head_sha": "bbbbbbb"}}, 6),
                 ("status", {"repository": repo, "sha": "aaaaaaa"}, 5)]
        for event, payload, number in cases:
            pacing.FORCED.clear()
            self.assertEqual((self.send(event, payload), sorted(pacing.FORCED)), ((202, {"marked": 1}), [("o/a", number)]), event)

    def test_an_issue_comment_on_a_plain_issue_and_an_unknown_repository_mark_nothing(self):
        self.assertEqual(self.send("issue_comment", {"repository": {"full_name": "o/a"}, "issue": {"number": 5}}), (202, {"marked": 0}))
        self.assertEqual(self.send("pull_request", {"repository": {"full_name": "x/y"}, "pull_request": {"number": 5}}), (202, {"marked": 0}))
        self.assertEqual(self.send("status", {"repository": {"full_name": "o/a"}, "sha": "unknown"}), (202, {"marked": 0}))
        self.assertEqual(pacing.FORCED, {})

    def test_a_delivery_forces_the_loops_and_refreshes_the_list_once(self):
        five, six = pr.PRS["data"]
        for row in (five, six):
            pacing.finish("blocking", row, pacing.claim("blocking", row))
        self.assertIsNone(pacing.claim("blocking", five))
        self.send("pull_request", {"repository": {"full_name": "o/a"}, "pull_request": {"number": 5}})
        self.assertTrue(pacing.claim("blocking", five))
        self.assertIsNone(pacing.claim("blocking", six))
        self.assertEqual((self.refreshed, self.reloads), ([{("o/a", 5)}], [True]))
        self.assertTrue(pacing.webhook_live())
        self.send("issue_comment", {"repository": {"full_name": "o/a"}, "issue": {"number": 6, "pull_request": {}}})
        self.assertEqual(self.reloads, [True, False])

    def test_bad_json_and_oversized_bodies_are_refused(self):
        body = b"{not json"
        self.assertEqual(webhook.receive({"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": sign(body)}, body, len(body))[0], 400)
        self.assertEqual(webhook.receive({}, b"", webhook.MAX_BODY + 1)[0], 413)


class WebhookRefresh(Clean):
    def test_the_refresh_reads_the_list_and_checks_readiness_at_most_every_few_seconds(self):
        webhook.LAST["refresh"] = 0.0
        listed, checked = [], []
        with mock.patch.object(pr, "open_prs", lambda force=False: listed.append(force) or []), \
                mock.patch.object(pr.ready, "refresh", lambda repo, number, sha=None: checked.append((repo, number))):
            webhook.refresh({("o/a", 6), ("o/a", 5)})
            webhook.refresh({("o/a", 7)})
        self.assertEqual((listed, checked), ([True], [("o/a", 5), ("o/a", 6)]))


class HookRoute(Served):
    def post(self, body, headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request("POST", "/review/hook", body, headers)
        return conn.getresponse().status

    def test_the_hook_needs_no_login_only_the_signature(self):
        body = json.dumps({"zen": "x"}).encode()
        self.assertEqual(self.post(body, {"X-GitHub-Event": "ping", "X-Hub-Signature-256": sign(body)}), 200)
        self.assertEqual(self.post(body, {"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=0"}), 401)
        self.assertEqual(self.post(body, {"X-GitHub-Event": "ping"}), 401)

    def test_the_hook_is_off_without_a_secret_file(self):
        body = b"{}"
        with mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""):
            self.assertEqual(self.post(body, {"X-GitHub-Event": "ping", "X-Hub-Signature-256": sign(body)}), 404)


if __name__ == "__main__":
    unittest.main()
