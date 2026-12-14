import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fixtures import SECRET, TOKENS, Served
import chat
import pr_review as pr
import mcp_core as core
import mcp_http
import mcp_review
import mcp_server as server

READ_ONLY = {"review_list_prs", "review_get_findings", "linear_search_issues", "linear_get_issue", "linear_list_teams", "list_models", "review_summarize_for_linear", "ask_model", "review_ready_to_merge", "review_pr_status", "review_ci_status", "github_read",
             "chat_channels", "chat_archive_channel", "chat_read", "chat_post", "chat_react", "chat_upload", "chat_file_read", "chat_docs_list", "chat_doc_archive", "chat_profile_set", "chat_tasks_list", "chat_task_create", "chat_task_update", "chat_task_comment", "chat_delete",
             "memory_list", "memory_read", "memory_search", "memory_write", "memory_upload_doc", "memory_delete", "goals_list", "goals_manage",
             "codegraph_list", "codegraph_overview", "codegraph_search", "codegraph_symbol", "codegraph_audit", "codegraph_upload", "codegraph_build", "codegraph_upload_compiler_edges",
             "runtime_status_get", "runtime_status_verify",
             "github_list_repos", "github_repo_tree", "github_file_read", "github_list_commits",
             "learning_overview", "learning_graph", "learning_data",
             "review_list_learnings", "review_disprove_finding", "review_submit_bundle"}  # review_disprove_finding writes, but every signed-in caller may call it (the server checks)
LINEAR_READS = {"linear_search_issues", "linear_get_issue", "linear_list_teams"}
WRITES = {"review_run", "review_cancel", "review_post_disproval", "review_apply_suggestions", "linear_create_issue", "linear_update_issue", "linear_add_comment", "linear_issue_from_finding", "review_decide_learning", "agent_token_create", "agent_token_list", "agent_token_revoke",
          "learning_lesson_create", "learning_lesson_manage", "learning_settings_update",
          "github_branch_create", "github_file_write", "github_file_delete", "github_pr_create", "github_pr_comment",
          "chat_pin", "chat_task_delete", "chat_doc_delete", "codegraph_delete", "codegraph_oneoff_audit", "codegraph_radicle_audit", "codegraph_api_boundary_audit", "codegraph_spaghetti_audit", "codegraph_doorway_audit", "codegraph_fo4ide_boundary_audit", "codegraph_bloat_audit", "director_dm_read", "director_dm_post", "chat_ban", "chat_unban", "chat_lockdown", "director_shift_report", "director_rules_list", "director_rules_manage"}
TOKEN_TOOLS = {"agent_token_create", "agent_token_list", "agent_token_revoke"}
OWNER_ONLY = {"runtime_status_update", "re_stats", "re_search", "re_symbols", "re_read_doc", "flow_board_get", "flow_board_update", "flow_node_create", "flow_node_update", "flow_node_delete", "flow_edge_manage"}
WRITE_ARGS = {"review_run": {"repo": "o/a", "number": 1}, "review_cancel": {"repo": "o/a", "number": 1, "model": "sonnet"},
              "review_post_disproval": {"repo": "o/a", "number": 1, "tag": "A-F1", "summary": "x"},
              "review_apply_suggestions": {"repo": "o/a", "number": 1, "sha": "a" * 40, "items": [{"path": "a.py", "start_line": 1, "end_line": 1, "replacement": "x"}]},
              "linear_create_issue": {"team": "ENG", "title": "x"},
              "linear_update_issue": {"identifier": "ENG-1", "title": "x"}, "linear_add_comment": {"identifier": "ENG-1", "body": "x"},
              "linear_issue_from_finding": {"repo": "o/a", "number": 1, "finding_id": "F1", "team": "ENG"},
              "review_decide_learning": {"id": "L1", "decision": "approve"},
              "learning_lesson_create": {"text": "Check null pointers"},
              "learning_lesson_manage": {"action": "approve", "id": "L1"},
              "learning_settings_update": {"votes": 3},
              "codegraph_oneoff_audit": {"repo": "o/a"},
              "codegraph_radicle_audit": {"repo": "o/a"},
              "codegraph_api_boundary_audit": {"repo": "o/a"},
              "codegraph_spaghetti_audit": {"repo": "o/a"},
              "codegraph_doorway_audit": {"repo": "o/a"},
              "codegraph_fo4ide_boundary_audit": {"repo": "o/a"},
              "codegraph_bloat_audit": {"repo": "o/a"},
              "github_branch_create": {"repo": "o/a", "branch": "agent/test"},
              "github_file_write": {"repo": "o/a", "path": "docs/a.md", "branch": "agent/test", "content": "hi", "message": "add"},
              "github_file_delete": {"repo": "o/a", "path": "docs/a.md", "branch": "agent/test", "message": "rm"},
              "github_pr_create": {"repo": "o/a", "title": "Test PR", "head": "agent/test"},
              "github_pr_comment": {"repo": "o/a", "number": 1, "body": "hello"},
              "agent_token_create": {"name": "bot-one"}, "agent_token_list": {}, "agent_token_revoke": {"name": "bot-one"},
              "chat_pin": {"channel": "general", "message_id": 1}, "chat_task_delete": {"id": 1}, "chat_doc_delete": {"id": "a" * 16}, "codegraph_delete": {"id": "a" * 32},
              "director_dm_read": {}, "director_dm_post": {"text": "private"},
              "chat_ban": {"target": "agent:rogue", "reason": "spam"}, "chat_unban": {"target": "agent:rogue"}, "chat_lockdown": {"enabled": False}, "director_shift_report": {"action": "get"}, "director_rules_list": {}, "director_rules_manage": {"action": "add", "title": "x", "content": "y"}}


class Access(Served):
    def test_the_proxy_secret_is_still_required(self):
        for secret in (None, "wrong", SECRET + "x"):
            status, _, data = self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="owner", secret=secret)
            self.assertEqual((status, json.loads(data)), (403, {"error": "forbidden"}))
        self.assertEqual(self.gh.calls, [])

    def test_a_missing_or_malformed_token_is_a_401_with_a_challenge(self):
        for headers in ({}, {"Authorization": "Bearer short"}, {"Authorization": "Basic " + "x" * 30}, {"Authorization": "Bearer"}, {"Authorization": "Bearer " + "a b" * 10},
                        {"Authorization": "Bearer " + "x" * 300}, {"Authorization": "Bearer " + "é" * 25}):
            status, resp, data = self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=headers)
            self.assertEqual(status, 401, headers)
            self.assertEqual(resp.getheader("WWW-Authenticate"), 'Bearer realm="pr-review"')
            self.assertIn("Bearer", json.loads(data)["error"])
        self.assertEqual(self.gh.calls, [])

    def test_a_token_github_rejects_is_a_401(self):
        status, resp, _ = self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="badtoken")
        self.assertEqual((status, resp.getheader("WWW-Authenticate")), (401, 'Bearer realm="pr-review"'))

    def test_a_valid_token_that_is_not_authorised_is_a_403(self):
        for name in ("outsider", "pending", "noscope"):
            status, _, data = self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=name)
            self.assertEqual(status, 403, name)
            self.assertIn("read:org", json.loads(data)["error"])
        self.assertIn(("/user/memberships/orgs/o", TOKENS["outsider"]), self.gh.calls)

    def test_the_login_header_from_the_proxy_is_never_trusted(self):
        message = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        status, _, _ = self.request(body=message, headers={"X-Auth-Request-Preferred-Username": "boss"})
        self.assertEqual(status, 401)
        status, out = self.rpc("member", "tools/list", headers={"X-Auth-Request-Preferred-Username": "boss"})
        self.assertEqual({t["name"] for t in out["result"]["tools"]}, READ_ONLY - LINEAR_READS)

    def test_owners_get_every_tool_and_the_org_check_is_skipped_for_them(self):
        for name in ("owner", "other"):
            status, out = self.rpc(name, "tools/list")
            self.assertEqual({t["name"] for t in out["result"]["tools"]}, READ_ONLY | WRITES | OWNER_ONLY)
        self.assertEqual({path for path, _ in self.gh.calls}, {"/user"})
        with mock.patch.object(mcp_review, "api", return_value={"queued": True}) as api:
            status, result = self.tool("owner", "review_run", {"repo": "o/a", "number": 3})
        self.assertEqual((status, result["isError"]), (200, False))
        api.assert_called_once()

    def test_members_see_and_may_call_only_the_read_only_tools(self):
        status, out = self.rpc("member", "tools/list")
        self.assertEqual({t["name"] for t in out["result"]["tools"]}, READ_ONLY - LINEAR_READS)
        self.assertEqual(self.tool("member", "list_models")[1]["isError"], False)
        for name in sorted(WRITES | TOKEN_TOOLS):
            with mock.patch.dict(server.TOOLS[name], {"fn": mock.Mock()}) as patched:
                status, result = self.tool("member", name, WRITE_ARGS[name])
                self.assertEqual((status, result["isError"]), (200, True), name)
                self.assertIn("owner only", result["content"][0]["text"])
                patched["fn"].assert_not_called()

    def test_a_goals_write_matches_the_goals_page(self):
        self.assertNotIn("/review/api/goals", pr.OWNER_ROUTES)
        self.assertNotIn("/review/api/goals", pr.OWNER_READS)
        out = self.rpc("member", "tools/list")[1]
        self.assertIn("goals_manage", {t["name"] for t in out["result"]["tools"]})

    def test_the_organisation_comes_from_the_first_configured_repository(self):
        with mock.patch.object(pr, "REPOS", ["acme/x", "o/a"]):
            self.rpc("member", "ping")
        self.assertEqual(self.gh.calls[-1][0], "/user/memberships/orgs/acme")
        with mock.patch.object(pr, "REPOS", []):
            self.assertEqual(self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="outsider")[0], 403)

    def test_a_later_repository_does_not_admit_its_organisation(self):
        self.gh.org_membership[("member", "acme")] = (404, {"message": "Not Found"})
        with mock.patch.object(pr, "REPOS", ["acme/x", "o/a"]):
            self.assertEqual(self.rpc("member", "ping")[0], 403)
        self.assertEqual([p for p, _ in self.gh.calls if p.startswith("/user/memberships/orgs/")], ["/user/memberships/orgs/acme"])

    def test_mcp_org_names_the_one_organisation_that_admits(self):
        self.gh.org_membership[("member", "acme")] = (404, {"message": "Not Found"})
        with mock.patch.object(pr, "REPOS", ["acme/x", "o/a"]), mock.patch.dict(os.environ, {"MCP_ORG": " o "}):
            self.assertEqual(self.rpc("member", "ping")[0], 200)
        self.assertEqual([p for p, _ in self.gh.calls if p.startswith("/user/memberships/orgs/")], ["/user/memberships/orgs/o"])
        mcp_http.CACHE.clear()
        self.gh.calls.clear()
        with mock.patch.dict(os.environ, {"MCP_ORG": "o/a"}):
            self.assertEqual(self.rpc("member", "ping")[0], 403)
        self.assertEqual([p for p, _ in self.gh.calls], ["/user"])
        mcp_http.CACHE.clear()
        self.gh.org_membership[("member", "o")] = (500, {"message": "boom"})
        self.assertEqual(self.rpc("member", "ping")[0], 502)

    def test_no_caller_over_https_manages_agent_tokens(self):
        for name in sorted(TOKEN_TOOLS):
            with mock.patch.dict(server.TOOLS[name], {"fn": mock.Mock(return_value={})}) as patched:
                status, result = self.tool("owner", name, WRITE_ARGS[name])
                self.assertEqual((status, result["isError"]), (200, True), name)
                self.assertIn("/review/api/agent-tokens", result["content"][0]["text"])
                patched["fn"].assert_not_called()

    def test_an_owner_token_writes_only_with_the_repo_and_organisation_scopes(self):
        self.gh.org_membership[("owner", "o")] = (200, {"state": "active"})
        for scopes in (None, "", "read:org", "repo", "public_repo, read:org", "read:user, user:email", "repo:status, read:org"):
            mcp_http.CACHE.clear()
            self.gh.scopes["owner"] = scopes
            names = {t["name"] for t in self.rpc("owner", "tools/list")[1]["result"]["tools"]}
            self.assertEqual(names, READ_ONLY - LINEAR_READS, scopes)
            with mock.patch.dict(server.TOOLS["review_run"], {"fn": mock.Mock()}) as patched:
                result = self.tool("owner", "review_run", WRITE_ARGS["review_run"])[1]
                self.assertIn("scopes", result["content"][0]["text"])
                patched["fn"].assert_not_called()
        for scopes in ("repo, read:org", "repo,write:org", "admin:org, gist, repo"):
            mcp_http.CACHE.clear()
            self.gh.scopes["owner"] = scopes
            names = {t["name"] for t in self.rpc("owner", "tools/list")[1]["result"]["tools"]}
            self.assertEqual(names, READ_ONLY | WRITES | OWNER_ONLY, scopes)

    def test_a_narrow_owner_token_still_needs_the_organisation(self):
        self.gh.scopes["owner"] = "read:user"
        self.assertEqual(self.rpc("owner", "ping")[0], 403)

    def test_without_a_team_members_cannot_read_linear(self):
        for name, args in (("linear_search_issues", {}), ("linear_get_issue", {"identifier": "ENG-1"}), ("linear_list_teams", {})):
            with mock.patch.dict(server.TOOLS[name], {"fn": mock.Mock(return_value={})}) as patched:
                status, result = self.tool("member", name, args)
                self.assertEqual((status, result["isError"]), (200, True), name)
                self.assertIn("MCP_TEAM", result["content"][0]["text"])
                patched["fn"].assert_not_called()
                self.assertFalse(self.tool("owner", name, args)[1]["isError"], name)

    def test_the_team_rule_decides_who_signs_in_and_reads_linear(self):
        path = "/orgs/o/teams/core/memberships/alice"
        with mock.patch.dict(os.environ, {"MCP_TEAM": "core"}):
            for answer, want in (((404, {}), 403), ((403, {}), 403), ((200, {"state": "pending"}), 403), ((500, {}), 502), ((200, {"state": "active"}), 200)):
                mcp_http.CACHE.clear()
                self.gh.teams[path] = answer
                self.assertEqual(self.rpc("member", "ping")[0], want, answer)
            self.assertEqual(self.gh.calls[-1][0], path)
            names = {t["name"] for t in self.rpc("member", "tools/list")[1]["result"]["tools"]}
            self.assertEqual(names, READ_ONLY)
            self.gh.calls.clear()
            self.assertEqual(self.rpc("owner", "ping")[0], 200)
            self.assertEqual([p for p, _ in self.gh.calls], ["/user"])

    def test_the_dashboard_login_list_applies_to_everyone_but_owners(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"someone"}):
            self.assertEqual(self.rpc("member", "ping")[0], 403)
            self.assertEqual(self.rpc("owner", "ping")[0], 200)

    def test_github_being_down_is_a_502_and_is_not_remembered(self):
        self.gh.down = True
        self.assertEqual(self.rpc("member", "ping")[0], 502)
        self.gh.down = False
        self.assertEqual(self.rpc("member", "ping")[0], 200)

    def test_github_login_is_lowercased_for_the_owner_check(self):
        self.assertEqual(mcp_http.verdict(TOKENS["owner"]), ("ok", "boss", True))


class ChatDeletes(Served):
    def setUp(self):
        super().setUp()
        self.data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.data, True)
        for patcher in (mock.patch.object(pr, "DATA", self.data), mock.patch.dict(os.environ, {"DIRECTOR_IPS": "127.0.0.1", "MCP_CLIENT_HEADER": "X-Review-Client"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.director = {"headers": {"X-Review-Client": "127.0.0.1"}}

    def test_a_director_who_is_not_the_owner_cannot_delete_a_document(self):
        doc = chat.save_upload("boss", "brief.txt", text="hi")
        status, result = self.tool("member", "chat_doc_delete", {"id": doc["id"]}, **self.director)
        self.assertEqual((status, result["isError"]), (200, True))
        self.assertIn("only the owner can delete documents", result["content"][0]["text"])
        self.assertEqual([d["id"] for d in chat.list_docs()["docs"]], [doc["id"]])
        self.assertEqual(self.tool("owner", "chat_doc_delete", {"id": doc["id"]}, **self.director)[1]["isError"], False)
        self.assertEqual(chat.list_docs()["docs"], [])

    def test_a_task_needs_its_author_or_a_director(self):
        task = chat.create_task("boss", "Owner task")["task"]
        with self.assertRaises(ValueError) as caught:
            chat.delete_task("alice", task_id=task["id"])
        self.assertIn("task author", str(caught.exception))
        self.assertEqual([t["id"] for t in chat.list_tasks()["tasks"]], [task["id"]])
        self.assertEqual(self.tool("member", "chat_task_delete", {"id": task["id"]}, **self.director)[1]["isError"], False)
        self.assertEqual(chat.list_tasks()["tasks"], [])


class Cache(Served):
    def test_a_positive_answer_is_reused_for_one_minute(self):
        for _ in range(3):
            self.assertEqual(self.rpc("member", "ping")[0], 200)
        self.assertEqual(len(self.gh.calls), 2)
        self.clock[0] += 59
        self.rpc("member", "ping")
        self.assertEqual(len(self.gh.calls), 2)
        self.clock[0] += 2
        self.rpc("member", "ping")
        self.assertEqual(len(self.gh.calls), 4)

    def test_negative_answers_are_reused_for_thirty_seconds(self):
        for name, want in (("outsider", 403), ("badtoken", 401)):
            before = len(self.gh.calls)
            for _ in range(3):
                self.assertEqual(self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=name)[0], want)
            asked = len(self.gh.calls) - before
            self.clock[0] += 31
            self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=name)
            self.assertEqual(len(self.gh.calls) - before, 2 * asked, name)

    def test_the_cache_is_keyed_by_a_hash_and_bounded(self):
        self.rpc("owner", "ping")
        self.assertEqual(list(mcp_http.CACHE), [hashlib.sha256(TOKENS["owner"].encode()).hexdigest()])
        with mock.patch.object(mcp_http, "CACHE_MAX", 2):
            for name in ("member", "outsider", "other"):
                self.rpc(name, "ping")
        self.assertEqual(len(mcp_http.CACHE), 2)

    def test_checks_with_github_are_rate_limited_for_everyone(self):
        with mock.patch.object(mcp_http, "VALIDATIONS", 2):
            self.assertEqual([self.guess(i) for i in range(4)], [401, 401, 429, 429])

    def guess(self, i, headers=None):
        return self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="ghp_" + str(i).ljust(36, "z"), headers=headers)[0]

    def test_a_value_that_is_no_token_costs_nothing(self):
        with mock.patch.object(mcp_http, "VALIDATIONS", 2):
            for sent in ("g" * 40, "ghp_short" + "x" * 11, "xyz_" + "a" * 40, "prr_" + "a" * 20, "prr_" + "a" * 44, "A" * 40) * 2:
                self.assertEqual(self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=sent)[0], 401, sent)
            self.assertEqual(self.gh.calls, [])
            self.assertEqual(self.rpc("member", "ping")[0], 200)

    def test_wrong_agent_tokens_do_not_use_the_github_checks(self):
        with mock.patch.object(mcp_http, "VALIDATIONS", 2):
            self.assertEqual([self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="prr_" + "g" * 43)[0] for _ in range(4)], [401, 401, 429, 429])
            self.assertEqual(self.rpc("member", "ping")[0], 200)

    def test_a_flood_cannot_expire_a_token_that_signed_in_before(self):
        self.assertEqual(self.rpc("member", "ping")[0], 200)
        self.clock[0] += mcp_http.POSITIVE_TTL + 1
        with mock.patch.object(mcp_http, "VALIDATIONS", 2):
            self.assertEqual([self.guess(i) for i in range(3)], [401, 401, 429])
            self.assertEqual(self.rpc("member", "ping")[0], 200)
            self.assertEqual(self.rpc("owner", "ping")[0], 429)

    def test_a_token_that_stops_working_loses_its_reserved_check(self):
        self.assertEqual(self.rpc("member", "ping")[0], 200)
        self.clock[0] += mcp_http.POSITIVE_TTL + 1
        self.gh.org_membership[("member", "o")] = (404, {})
        self.assertEqual(self.rpc("member", "ping")[0], 403)
        self.clock[0] += mcp_http.NEGATIVE_TTL + mcp_http.VALIDATION_WINDOW + 1
        with mock.patch.object(mcp_http, "VALIDATIONS", 2):
            self.assertEqual([self.guess(i) for i in range(2)], [401, 401])
            self.assertEqual(self.rpc("member", "ping")[0], 429)

    def test_one_client_address_cannot_use_up_the_checks(self):
        flood = {"CF-Connecting-IP": "203.0.113.9"}
        with mock.patch.dict(os.environ, {"MCP_CLIENT_HEADER": "CF-Connecting-IP"}), mock.patch.object(mcp_http, "VALIDATIONS", 4), \
                mock.patch.object(mcp_http, "CLIENT_VALIDATIONS", 2, create=True):
            codes = [self.guess(i, dict(flood, **{"X-Forwarded-For": f"198.51.100.{i}"})) for i in range(6)]
            self.assertEqual(codes, [401, 401, 429, 429, 429, 429])
            self.assertEqual(self.rpc("member", "ping", headers={"CF-Connecting-IP": "203.0.113.10"})[0], 200)

    def test_ipv6_clients_are_one_per_64_network_and_mapped_ipv4_stays_ipv4(self):
        with mock.patch.dict(os.environ, {"MCP_CLIENT_HEADER": "CF-Connecting-IP"}), mock.patch.object(mcp_http, "CLIENT_VALIDATIONS", 1, create=True):
            sent = ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", "2001:db8:1:3::1", "::ffff:203.0.113.1", "::ffff:203.0.113.2", "203.0.113.1")
            self.assertEqual([self.guess(i, {"CF-Connecting-IP": a}) for i, a in enumerate(sent)], [401, 429, 401, 401, 401, 429])

    def test_without_a_usable_client_address_only_the_shared_limit_applies(self):
        with mock.patch.object(mcp_http, "CLIENT_VALIDATIONS", 1, create=True):
            self.assertEqual([self.guess(i, {"CF-Connecting-IP": "203.0.113.9"}) for i in range(3)], [401] * 3)
            with mock.patch.dict(os.environ, {"MCP_CLIENT_HEADER": "X-Forwarded-For"}):
                self.assertEqual([self.guess(i + 10, {"X-Forwarded-For": "203.0.113.9, 10.0.0.1"}) for i in range(3)], [401] * 3)
                self.assertEqual([self.guess(i + 20) for i in range(3)], [401] * 3)


class Abuse(Served):
    def test_a_foreign_origin_is_refused_and_no_origin_is_fine(self):
        message = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        for origin in ("http://evil.example", "null", f"http://localhost:{self.port}", f"https://127.0.0.1:{self.port}x"):
            self.assertEqual(self.request(body=message, token="owner", headers={"Origin": origin})[0], 403, origin)
        self.assertEqual(self.request(body=message, token="owner", headers={"Origin": f"http://127.0.0.1:{self.port}"})[0], 200)
        self.assertEqual(self.request(body=message, token="owner")[0], 200)

    def test_a_body_over_the_cap_is_a_413(self):
        with mock.patch.object(mcp_http, "MAX_BODY", 1 << 20):
            status, _, data = self.request(raw=b"x" * (mcp_http.MAX_BODY + 1), token="owner")
            self.assertEqual(status, 413)
            self.assertIn("too large", json.loads(data)["error"])
            self.assertEqual(self.request(raw=b'{"jsonrpc":"2.0","id":1,"method":"ping"}' + b" " * (mcp_http.MAX_BODY - 50), token="owner")[0], 200)

    def test_a_bad_content_length_is_a_400(self):
        status, _, _ = self.request(token="owner", headers={"Content-Length": "abc"}, raw=b"")
        self.assertEqual(status, 400)

    def test_requests_per_login_are_limited(self):
        with mock.patch.object(mcp_http, "RATE_CALLS", 3):
            codes = [self.rpc("member", "ping")[0] for _ in range(4)]
            status, resp, _ = self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="member")
            self.assertEqual(codes, [200, 200, 200, 429])
            self.assertEqual(status, 429)
            self.assertGreater(int(resp.getheader("Retry-After")), 0)
            self.assertEqual(self.rpc("owner", "ping")[0], 200)
            self.clock[0] += mcp_http.RATE_WINDOW + 1
            self.assertEqual(self.rpc("member", "ping")[0], 200)

    def pings(self, count):
        return self.request(body=[{"jsonrpc": "2.0", "id": n, "method": "ping"} for n in range(count)], token="member")

    def test_a_batch_costs_one_request_per_call(self):
        with mock.patch.object(mcp_http, "RATE_CALLS", 6):
            self.assertEqual(self.pings(4)[0], 200)
            with mock.patch.object(server, "handle_message") as handled:
                status, resp, _ = self.pings(4)
            self.assertEqual(status, 429)
            self.assertGreater(int(resp.getheader("Retry-After")), 0)
            handled.assert_not_called()
            self.assertEqual([self.rpc("member", "ping")[0] for _ in range(2)], [200, 429])

    def test_a_batch_larger_than_the_window_is_refused_not_an_error(self):
        with mock.patch.object(mcp_http, "RATE_CALLS", 3):
            self.assertEqual(self.pings(8)[0], 429)

    def test_a_batch_is_never_charged_more_than_its_cap(self):
        with mock.patch.object(mcp_http, "RATE_CALLS", server.MAX_BATCH + 10):
            self.assertEqual(json.loads(self.pings(server.MAX_BATCH + 5)[2])["error"]["code"], -32600)
            self.assertEqual(self.pings(10)[0], 200)
            self.assertEqual(self.rpc("member", "ping")[0], 429)

    def test_get_and_delete_are_405_with_allow_post_and_other_paths_are_unchanged(self):
        for method in ("GET", "DELETE"):
            status, resp, _ = self.request(method=method)
            self.assertEqual((status, resp.getheader("Allow")), (405, "POST"), method)
        self.assertEqual(self.request(method="GET", secret=None)[0], 403)
        self.assertEqual(self.request(method="DELETE", path="/review/api/state")[0], 501)
        self.assertEqual(self.request(method="POST", path="/review/mcpx", body={}, token="owner")[0], 403)


class Messages(Served):
    def test_notifications_and_responses_get_202_and_no_body(self):
        for message in ({"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 3, "result": {}},
                        [{"jsonrpc": "2.0", "method": "notifications/initialized"}]):
            status, _, data = self.request(body=message, token="member")
            self.assertEqual((status, data), (202, b""), message)

    def test_a_batch_is_answered_with_a_list(self):
        status, _, data = self.request(body=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                             {"jsonrpc": "2.0", "id": "b", "method": "tools/list"}], token="member")
        out = json.loads(data)
        self.assertEqual((status, [r["id"] for r in out]), (200, [1, "b"]))
        self.assertEqual(json.loads(self.request(body=[{"jsonrpc": "2.0", "id": n, "method": "ping"} for n in range(21)], token="member")[2])["error"]["code"], -32600)

    def test_a_batch_cannot_get_a_member_past_the_owner_check(self):
        fn = mock.Mock()
        with mock.patch.dict(server.TOOLS["review_run"], {"fn": fn}):
            _, _, data = self.request(body=[{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "review_run", "arguments": WRITE_ARGS["review_run"]}}], token="member")
        self.assertTrue(json.loads(data)[0]["result"]["isError"])
        fn.assert_not_called()

    def test_garbage_is_a_400_json_rpc_parse_error(self):
        for raw in (b"{nope", b"\xff\xfe", b""):
            status, _, data = self.request(raw=raw, token="member")
            self.assertEqual((status, json.loads(data)["error"]["code"]), (400, -32700), raw)

    def test_initialize_and_protocol_errors_work_over_http(self):
        status, out = self.rpc("member", "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(out["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(self.rpc("member", "nope")[1]["error"]["code"], -32601)
        self.assertEqual(self.rpc("member", "tools/call", {"name": "nope"})[1]["error"]["code"], -32602)


class Audit(Served):
    def captured(self):
        out = io.StringIO()
        return out, mock.patch.object(sys, "stdout", out)

    def test_every_tool_call_is_an_audit_line_with_the_real_login(self):
        out, patch = self.captured()
        with patch, mock.patch.object(mcp_review, "api", return_value={}), mock.patch.object(core, "http", return_value=(200, b"{}")):
            self.tool("owner", "review_run", {"repo": "o/a", "number": 3, "model": "opus"})
            self.tool("member", "review_run", {"repo": "o/a", "number": 4})
            self.tool("member", "list_models")
            self.tool("member", "ask_model", {"model": "sonnet", "prompt": "private words"})
        lines = [line for line in out.getvalue().splitlines() if line.startswith("audit")]
        self.assertIn('audit boss /review/mcp review_run {"repo": "o/a", "number": 3, "model": "opus"}', lines)
        self.assertIn('audit refused alice /review/mcp review_run {"repo": "o/a", "number": 4}', lines)
        self.assertIn("audit alice /review/mcp list_models {}", lines)
        self.assertIn('audit alice /review/mcp ask_model {"model": "sonnet"}', lines)
        self.assertNotIn("private words", out.getvalue())

    def test_write_calls_reach_the_dashboard_api_as_the_caller_not_the_first_owner(self):
        seen = []

        def http(req, timeout, limit=0):
            seen.append(dict(req.header_items()))
            return 200, b'{"cancelled":0}'
        with mock.patch.object(core, "http", http), mock.patch.dict("os.environ", {"SETTINGS_OWNERS": "first, boss"}):
            self.assertFalse(self.tool("owner", "review_cancel", {"repo": "o/a", "number": 5, "model": "sonnet"})[1]["isError"])
            self.assertFalse(self.tool("other", "review_cancel", {"repo": "o/a", "number": 5, "model": "sonnet"})[1]["isError"])
        self.assertEqual([h["X-auth-request-preferred-username"] for h in seen], ["boss", "other"])
        self.assertEqual({h["X-review-proxy"] for h in seen}, {SECRET})

    def test_the_token_never_shows_up_in_output_logs_errors_or_audit_lines(self):
        out, patch = self.captured()
        err = io.StringIO()
        seen = []
        with patch, mock.patch.object(sys, "stderr", err):
            for name in TOKENS:
                for body in ({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "review_run", "arguments": {"repo": "o/a", "number": 1}}}):
                    status, resp, data = self.request(body=body, token=name)
                    seen += [data.decode(), str(resp.headers)]
            self.gh.down = True
            mcp_http.CACHE.clear()
            seen.append(self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="member")[2].decode())
            seen.append(self.request(raw=b"x" * (mcp_http.MAX_BODY + 1), token="member")[2].decode())
        everything = "\n".join(seen) + out.getvalue() + err.getvalue()
        self.assertIn("audit", out.getvalue())
        for token in TOKENS.values():
            self.assertNotIn(token, everything)
            self.assertNotIn(token[4:], everything)
        self.assertNotIn("Authorization", out.getvalue() + err.getvalue())
        self.assertNotIn("Bearer", out.getvalue() + err.getvalue())

    def test_a_github_failure_message_carries_no_token(self):
        self.gh.down = True
        status, resp, data = self.request(body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="member")
        self.assertEqual(status, 502)
        self.assertNotIn(TOKENS["member"], data.decode())


class ClientAddress(unittest.TestCase):
    forged = {"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "1.2.3.4", "X-Real-IP": "1.2.3.4"}

    def test_headers_the_client_can_write_are_not_trusted_unless_the_setting_names_one(self):
        with mock.patch.dict(os.environ, {"MCP_CLIENT_HEADER": ""}):
            self.assertEqual(mcp_http.client_ip(self.forged, "8.8.4.4"), "8.8.4.4")
            self.assertEqual(mcp_http.client_ip(self.forged), "")
        with mock.patch.dict(os.environ, {"MCP_CLIENT_HEADER": "X-Review-Client"}):
            self.assertEqual(mcp_http.client_ip(dict(self.forged, **{"X-Review-Client": "203.0.113.7"}), "172.18.0.4"), "203.0.113.7")
            self.assertEqual(mcp_http.client_ip(self.forged, "8.8.4.4"), "8.8.4.4")
            self.assertEqual(mcp_http.client_ip({"X-Review-Client": "not an address"}, "8.8.4.4"), "8.8.4.4")

    def test_a_proxy_or_loopback_socket_address_is_not_a_client_address(self):
        with mock.patch.dict(os.environ, {"MCP_CLIENT_HEADER": ""}):
            for peer in ("172.18.0.2", "10.0.0.5", "192.168.1.9", "127.0.0.1", "::1", "169.254.1.1", "fe80::1", "::ffff:172.18.0.2", "0.0.0.0"):
                self.assertEqual(mcp_http.client_ip({"X-Forwarded-For": "1.2.3.4"}, peer), "", peer)
            self.assertEqual(mcp_http.client_ip({}, "2606:4700::1111"), "2606:4700::1111")

    def test_a_forged_header_does_not_make_a_director(self):
        with mock.patch.dict(os.environ, {"MCP_CLIENT_HEADER": "", "DIRECTOR_IPS": "1.2.3.4"}):
            self.assertFalse(mcp_http.is_director_ip(mcp_http.client_ip(self.forged, "172.18.0.4")))


class GitHubRequest(unittest.TestCase):
    def test_the_response_headers_are_handed_back_in_lower_case_when_asked(self):
        resp = mock.MagicMock(status=200, headers={"X-OAuth-Scopes": "repo, read:org"})
        resp.__enter__.return_value = resp
        resp.read.return_value = b'{"login":"x"}'
        seen = {}
        with mock.patch.object(core.OPENER, "open", return_value=resp):
            self.assertEqual(mcp_http.github("/user", "tok", seen), (200, {"login": "x"}))
            self.assertEqual(mcp_http.github("/user", "tok"), (200, {"login": "x"}))
        self.assertEqual(seen, {"x-oauth-scopes": "repo, read:org"})

    def test_the_user_token_goes_to_api_github_com_as_a_bearer_and_nowhere_else(self):
        with mock.patch.object(core, "http", return_value=(200, b'{"login":"x"}')) as http:
            self.assertEqual(mcp_http.github("/user", "tok"), (200, {"login": "x"}))
        req = http.call_args.args[0]
        self.assertEqual((req.full_url, req.get_header("Authorization"), http.call_args.args[1]), ("https://api.github.com/user", "Bearer tok", mcp_http.TIMEOUT))
        with mock.patch.object(core, "http", return_value=(200, b"<html>")):
            self.assertEqual(mcp_http.github("/user", "tok"), (200, None))


if __name__ == "__main__":
    unittest.main()
