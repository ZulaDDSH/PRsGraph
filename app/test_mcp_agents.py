import json
import unittest
from unittest import mock

from test_mcp_server import Env, call, data, text
from test_mcp_http import OWNER_ONLY, READ_ONLY, WRITES, Served
import mcp_agents
import mcp_core as core
import mcp_review
import mcp_server as server
import pr_review as pr


def issue(name="bot-one", role=None):
    return data(call("agent_token_create", dict({"name": name}, **({"role": role} if role else {}))))


class Tokens(Env):
    def test_a_token_is_shown_once_and_only_its_hash_is_stored(self):
        out = issue()
        self.assertTrue(out["token"].startswith(mcp_agents.PREFIX))
        self.assertEqual((out["name"], out["role"]), ("bot-one", "read"))
        stored = (pr.DATA / mcp_agents.FILE).read_text(encoding="utf-8")
        self.assertNotIn(out["token"], stored)
        self.assertIn(mcp_agents.digest(out["token"]), stored)
        listed = data(call("agent_token_list"))["agents"]
        self.assertEqual([(a["name"], a["role"]) for a in listed], [("bot-one", "read")])
        self.assertNotIn(out["token"], json.dumps(listed))

    def test_lookup_finds_the_right_agent_and_nothing_else(self):
        first, second = issue("bot-one"), issue("bot-two", "owner")
        self.assertEqual(mcp_agents.lookup(first["token"]), ("bot-one", "read"))
        self.assertEqual(mcp_agents.lookup(second["token"]), ("bot-two", "owner"))
        self.assertIsNone(mcp_agents.lookup(first["token"] + "x"))
        self.assertIsNone(mcp_agents.lookup(mcp_agents.PREFIX + "a" * 43))

    def test_names_are_unique_and_checked(self):
        issue()
        self.assertIn("exists", text(call("agent_token_create", {"name": "bot-one"})))
        for bad in ("A", "x", "Bot One", "-bot", "a" * 40, "bot/1"):
            self.assertTrue(call("agent_token_create", {"name": bad})["isError"], bad)
        self.assertTrue(call("agent_token_create", {"name": "bot-two", "role": "admin"})["isError"])

    def test_at_most_fifty_agents(self):
        with mock.patch.object(mcp_agents, "MAX_AGENTS", 2):
            issue("bot-one")
            issue("bot-two")
            self.assertIn("at most 2", text(call("agent_token_create", {"name": "bot-three"})))

    def test_revoking_signs_the_agent_out_and_an_unknown_name_is_an_error(self):
        token = issue()["token"]
        self.assertEqual(data(call("agent_token_revoke", {"name": "bot-one"})), {"revoked": "bot-one"})
        self.assertIsNone(mcp_agents.lookup(token))
        self.assertIn("no agent named", text(call("agent_token_revoke", {"name": "bot-one"})))

    def test_a_new_token_expires_after_ninety_days(self):
        with mock.patch.object(mcp_agents.time, "time", return_value=1000):
            out = issue()
        end = 1000 + 90 * 86400
        self.assertEqual(data(call("agent_token_list"))["agents"][0]["expires"], end)
        for at, want in ((end - 1, ("bot-one", "read")), (end, None)):
            with mock.patch.object(mcp_agents.time, "time", return_value=at):
                self.assertEqual(mcp_agents.lookup(out["token"]), want, at)

    def test_the_lifetime_is_chosen_within_a_year(self):
        with mock.patch.object(mcp_agents.time, "time", return_value=1000):
            token = data(call("agent_token_create", {"name": "bot-one", "days": 1}))["token"]
        self.assertIsNone(mcp_agents.lookup(token))
        for bad in (0, 366, "30", True):
            self.assertTrue(call("agent_token_create", {"name": "bot-two", "days": bad})["isError"], bad)
        self.assertEqual(list(mcp_agents.load()), ["bot-one"])

    def test_a_token_from_before_expiry_keeps_working_and_a_damaged_date_does_not(self):
        token = issue()["token"]
        agents = mcp_agents.load()
        del agents["bot-one"]["expires"]
        mcp_agents.save(agents)
        self.assertEqual(mcp_agents.lookup(token), ("bot-one", "read"))
        agents["bot-one"]["expires"] = "never"
        mcp_agents.save(agents)
        self.assertIsNone(mcp_agents.lookup(token))

    def test_a_damaged_file_signs_nobody_in_and_is_reported_to_owners(self):
        token = issue()["token"]
        (pr.DATA / mcp_agents.FILE).write_text("{not json", encoding="utf-8")
        self.assertIsNone(mcp_agents.lookup(token))
        self.assertIn("damaged", text(call("agent_token_list")))

    def test_no_signed_in_caller_manages_tokens_even_with_the_owner_role(self):
        for login in ("agent:bot-one", "boss"):
            for name, args in (("agent_token_create", {"name": "bot-two"}), ("agent_token_list", {}), ("agent_token_revoke", {"name": "bot-one"})):
                self.assertIn("/review/api/agent-tokens", text(call(name, args, ctx=server.Context(login, True))), name)
        self.assertEqual(mcp_agents.load(), {})

    def test_an_agent_cannot_post_disprovals_even_with_the_owner_role(self):
        ctx = mock.Mock(login="agent:bot-one", owner=True)
        args = {"repo": "o/a", "number": 1, "tag": "A-F1", "summary": "disproved"}
        with mock.patch.object(mcp_review, "api") as api:
            result = call("review_post_disproval", args, ctx=ctx)
        self.assertTrue(result["isError"])
        self.assertIn("cannot post disprovals", text(result))
        api.assert_not_called()
        with mock.patch.object(mcp_review, "api", return_value={"ok": True}) as api:
            human = call("review_post_disproval", args, ctx=mock.Mock(login="boss", owner=True))
        self.assertFalse(human["isError"])
        api.assert_called_once_with("POST", "/review/api/disprovals/comment", args)


class Reads(Env):
    def test_the_review_api_runs_as_a_dashboard_owner_for_an_agent(self):
        self.put("proxy-secret", "s")
        reply = (200, b'{"prs":[]}')
        token = core.CALLER.set("agent:bot-one")
        try:
            with mock.patch.object(core, "http", return_value=reply) as http:
                mcp_review.api("GET", "/review/api/state")
        finally:
            core.CALLER.reset(token)
        self.assertEqual(http.call_args.args[0].get_header("X-auth-request-preferred-username"), "nomad")

    def test_ready_to_merge_lists_ready_not_ready_and_drafts_without_untrusted_extras(self):
        ready = {"ready": [{"repo": "o/a", "number": 1, "title": "T" * 500, "url": "u", "author": "x", "sha": "s", "reviewers": ["sonnet"], "left_open": 0, "junk": 1}],
                 "others": [{"repo": "o/a", "number": 2, "title": "B", "why": "it has merge conflicts"}, {"repo": "o/b", "number": 9, "title": "C", "why": "x"}],
                 "draft_items": [{"repo": "o/a", "number": 3, "sha": "t", "draft_reasons": ["CI is failing"], "draft_wip": False}], "errors": {"o/z": "boom"}}
        with mock.patch.object(mcp_review, "api", return_value=ready):
            out = data(call("review_ready_to_merge", {"repo": "o/a"}))
            everything = data(call("review_ready_to_merge"))
        self.assertEqual((out["ready_total"], out["not_ready_total"], out["drafts_total"]), (1, 1, 1))
        self.assertEqual(everything["not_ready_total"], 2)
        self.assertEqual(len(out["ready"][0]["title"]), 200)
        self.assertNotIn("junk", out["ready"][0])
        self.assertEqual(out["not_ready"][0]["why"], "it has merge conflicts")
        self.assertEqual(out["drafts"][0]["draft_reasons"], ["CI is failing"])
        self.assertEqual(out["errors"], {"o/z": "boom"})

    def test_pr_status_joins_the_row_and_the_verdict(self):
        state = {"prs": [{"repo": "o/a", "number": 1, "title": "T", "draft": False, "checks": "success", "review": {"state": "done"}, "review_outcome": {"open": 0}, "sha": "abc", "branch": "b", "base": "main",
                          "conflicts": False, "fresh": {"state": "current"}, "waiting_findings": 0},
                         {"repo": "o/a", "number": 2, "draft": True, "review": {"state": "none"}}, {"repo": "o/a", "number": 3, "checks": "failure", "review": {"state": "done"}}]}
        ready = {"ready": [{"repo": "o/a", "number": 1}], "others": [{"repo": "o/a", "number": 3, "why": "CI is failing"}], "draft_items": [{"repo": "o/a", "number": 2, "draft_reasons": ["it has merge conflicts"]}]}

        def api(method, path, body=None):
            return state if path.split("?")[0].endswith("/state") else ready
        with mock.patch.object(mcp_review, "api", api):
            one = data(call("review_pr_status", {"repo": "o/a", "number": 1}))
            draft = data(call("review_pr_status", {"repo": "o/a", "number": 2}))
            failing = data(call("review_pr_status", {"repo": "o/a", "number": 3}))
            missing = call("review_pr_status", {"repo": "o/a", "number": 7})
        self.assertEqual((one["verdict"], one["fresh"], one["sha"], one["ci"]), ({"state": "ready"}, "current", "abc", "success"))
        self.assertEqual(draft["verdict"], {"state": "draft", "auto_drafted": True, "reasons": ["it has merge conflicts"]})
        self.assertEqual(failing["verdict"], {"state": "not_ready", "why": "CI is failing"})
        self.assertIn("not an open pull request", text(missing))


class GithubRead(Env):
    def test_only_allow_listed_paths_of_a_configured_owner_are_read_through_the_server(self):
        seen = []
        with mock.patch.object(pr, "gh", lambda path, accept=None: seen.append(path) or b'{"state": "success"}'):
            ok = data(call("github_read", {"path": "/repos/o/other/commits/abcdef1234/status"}))
            self.assertEqual(ok["json"], {"state": "success"})
            for bad in ("/repos/o/a/contents/secret.txt", "/repos/x/a/pulls/1", "/repos/o/a/pulls/../../contents/x", "/user", "https://evil.example/repos/o/a/pulls/1"):
                self.assertIn("path not allowed", text(call("github_read", {"path": bad})), bad)
        self.assertEqual(seen, ["/repos/o/other/commits/abcdef1234/status"])

    def test_a_github_failure_and_a_big_answer_are_reported_not_raised(self):
        with mock.patch.object(pr, "gh", side_effect=OSError("GitHub rate limit reached, calls resume in 6 minutes")):
            self.assertIn("rate limit reached", text(call("github_read", {"path": "/repos/o/a/pulls/1"})))
        with mock.patch.object(pr, "gh", lambda path, accept=None: b'{"a": "' + b"x" * 70_000 + b'"}'):
            out = data(call("github_read", {"path": "/repos/o/a/pulls/1"}))
        self.assertTrue(out["truncated"])


class GithubReadScope(Served):
    def read(self, token, path):
        with mock.patch.object(pr, "gh", return_value=b"{}") as gh, mock.patch("builtins.print") as shown:
            result = self.tool(token, "github_read", {"path": path})[1]
        return result["isError"], gh.call_count, " ".join(" ".join(map(str, c.args)) for c in shown.call_args_list if c.args and str(c.args[0]).startswith("audit"))

    def test_only_owners_read_repositories_the_board_does_not_track(self):
        reader, boss = issue()["token"], issue("bot-two", "owner")["token"]
        for token in ("member", reader):
            self.assertEqual(self.read(token, "/repos/o/other/pulls/1/files")[:2], (True, 0), token)
            self.assertEqual(self.read(token, "/repos/O/A/pulls/1/files")[:2], (False, 1), token)
        for token in ("owner", boss):
            self.assertEqual(self.read(token, "/repos/o/other/pulls/1/files")[:2], (False, 1), token)
            self.assertEqual(self.read(token, "/repos/x/a/pulls/1")[:2], (True, 0), token)

    def test_the_audit_line_holds_the_path_and_cuts_a_long_one(self):
        self.assertIn('"path": "/repos/o/a/pulls/1"', self.read("member", "/repos/o/a/pulls/1")[2])
        long = "/repos/o/a/branches/" + "b" * 250
        self.assertIn('"path": "/repos/o/a/branches/' + "b" * 150, self.read("member", long)[2])


class Signin(Served):
    def token(self, name="bot-one", role=None):
        return issue(name, role)["token"]

    def test_an_agent_signs_in_without_any_github_call_and_sees_only_what_its_role_allows(self):
        token = self.token()
        status, out = self.rpc(token, "tools/list")
        self.assertEqual((status, {t["name"] for t in out["result"]["tools"]}), (200, READ_ONLY))
        status, result = self.tool(token, "review_run", {"repo": "o/a", "number": 1})
        self.assertEqual((status, result["isError"]), (200, True))
        self.assertIn("owner only", result["content"][0]["text"])
        self.assertEqual(self.gh.calls, [])

    def test_an_owner_agent_gets_every_tool_except_token_management_by_itself(self):
        token = self.token("bot-two", "owner")
        status, out = self.rpc(token, "tools/list")
        self.assertEqual({t["name"] for t in out["result"]["tools"]}, READ_ONLY | WRITES | OWNER_ONLY)
        status, result = self.tool(token, "agent_token_list")
        self.assertIn("/review/api/agent-tokens", result["content"][0]["text"])
        self.assertEqual(self.gh.calls, [])

    def test_a_wrong_or_revoked_token_is_refused_with_a_challenge(self):
        token = self.token()
        for sent in (mcp_agents.PREFIX + "z" * 43, token + "x"):
            status, resp, body = self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=sent)
            self.assertEqual(status, 401)
            self.assertIn("Bearer", resp.getheader("WWW-Authenticate"))
        call("agent_token_revoke", {"name": "bot-one"})
        self.assertEqual(self.rpc(token, "ping")[0], 401)
        self.assertEqual(self.gh.calls, [])

    def test_guessing_agent_tokens_is_rate_limited(self):
        guess = mcp_agents.PREFIX + "g" * 43
        codes = [self.rpc(guess, "ping")[0] for _ in range(62)]
        self.assertEqual(codes[:60], [401] * 60)
        self.assertEqual(codes[-1], 429)

    def test_the_audit_line_names_the_agent(self):
        token = self.token()
        with mock.patch("builtins.print") as shown:
            self.tool(token, "list_models")
        self.assertTrue(any("audit" in str(c.args) and "agent?bot-one" in str(c.args) for c in shown.call_args_list))


class Dashboard(Served):
    def post(self, body, login="boss", extra=None):
        headers = {"X-Auth-Request-Preferred-Username": login, "X-Requested-With": "pr-review", **(extra or {})}
        status, _, data = self.request(raw=json.dumps(body).encode(), headers=headers, path="/review/api/agent-tokens")
        return status, json.loads(data)

    def test_a_settings_owner_creates_lists_and_revokes_tokens(self):
        status, out = self.post({"action": "create", "name": "bot-one", "role": "owner"}, "Boss")
        self.assertEqual(status, 200, out)
        self.assertEqual(self.rpc(out["token"], "ping")[0], 200)
        status, listed = self.post({"action": "list"})
        self.assertEqual([(a["name"], a["by"]) for a in listed["agents"]], [("bot-one", "boss")])
        self.assertEqual(self.post({"action": "revoke", "name": "bot-one"}), (200, {"revoked": "bot-one"}))
        self.assertEqual(self.rpc(out["token"], "ping")[0], 401)

    def test_everyone_else_is_refused_and_bad_requests_are_400(self):
        self.assertEqual(self.post({"action": "create", "name": "bot-one"}, "alice")[0], 403)
        self.assertEqual(self.post({"action": "create", "name": "bot-one"}, extra={"X-Requested-With": "x"})[0], 400)
        status, _, _ = self.request(raw=b'{"action":"list"}', headers={"X-Requested-With": "pr-review"}, token="owner", secret=None, path="/review/api/agent-tokens")
        self.assertEqual(status, 403)
        for body in ({}, {"action": "drop"}, {"action": "create"}, {"action": "create", "name": "bot-one", "role": "admin"}, {"action": "revoke", "name": "nobody"}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(mcp_agents.load(), {})


if __name__ == "__main__":
    unittest.main()
