import base64
import json
import unittest
from unittest import mock

import mcp_server as server
import pr_review as pr
from test_mcp_server import Env, call, data, text


class GitHubRepoMcpTools(Env):
    def setUp(self):
        super().setUp()
        old = list(pr.REPOS)
        pr.REPOS = ["o/a", "o/b"]
        self.addCleanup(setattr, pr, "REPOS", old)
    def test_github_repo_tools_are_read_only_and_available_to_agents(self):
        member = server.Context("agent:gemini-web", False, False, False)
        names = {t["name"] for t in server.list_tools({}, member)["tools"]}
        for tool_name in ("github_list_repos", "github_repo_tree", "github_file_read", "github_list_commits"):
            self.assertIn(tool_name, names)
            self.assertFalse(server.is_write(server.TOOLS[tool_name]))

    def test_list_repos_returns_configured_and_optional_org_metadata(self):
        out = data(call("github_list_repos"))
        self.assertEqual(out["configured_repos"], ["o/a", "o/b"])
        self.assertEqual(out["owners"], ["o"])

        org_payload = json.dumps([
            {"full_name": "o/a", "description": "Main repo", "default_branch": "main", "language": "C++", "private": True, "archived": False, "pushed_at": "2026-12-01T00:00:00Z", "html_url": "https://github.com/o/a"},
        ]).encode()
        with mock.patch.object(pr, "gh", return_value=org_payload) as gh:
            full = data(call("github_list_repos", {"include_org": True}))
        self.assertEqual(full["repos"][0]["repo"], "o/a")
        self.assertEqual(full["repos"][0]["default_branch"], "main")
        gh.assert_called_once()

    def test_repo_tree_lists_directory_and_recursive_tree(self):
        dir_payload = json.dumps([
            {"name": "README.md", "path": "README.md", "type": "file", "size": 120},
            {"name": "src", "path": "src", "type": "dir", "size": 0},
        ]).encode()
        with mock.patch.object(pr, "gh", return_value=dir_payload) as gh:
            out = data(call("github_repo_tree", {"repo": "o/a"}))
        self.assertEqual([e["name"] for e in out["entries"]], ["src", "README.md"])
        self.assertEqual(gh.call_args.args[0], "/repos/o/a/contents")

        tree_payload = json.dumps({
            "tree": [
                {"path": "src", "type": "tree"},
                {"path": "src/main.cpp", "type": "blob", "size": 500},
                {"path": "tests/t.cpp", "type": "blob", "size": 200},
            ],
            "truncated": False,
        }).encode()
        with mock.patch.object(pr, "gh", return_value=tree_payload):
            rec = data(call("github_repo_tree", {"repo": "o/a", "path": "src", "ref": "main", "recursive": True}))
        self.assertEqual([e["path"] for e in rec["entries"]], ["src/main.cpp"])

    def test_file_read_decodes_paginates_and_blocks_secret_files(self):
        for secret_path in (".env", "deploy/.env.prod", "keys/server.pem", "secrets/proxy-secret", "id_ed25519"):
            err = call("github_file_read", {"repo": "o/a", "path": secret_path})
            self.assertTrue(err["isError"], secret_path)
            self.assertIn("refused", text(err))

        body = "\n".join(f"line {i}" for i in range(1, 21))
        payload = json.dumps({
            "type": "file",
            "path": "src/main.cpp",
            "sha": "abc123",
            "size": len(body),
            "encoding": "base64",
            "content": base64.b64encode(body.encode()).decode(),
        }).encode()
        with mock.patch.object(pr, "gh", return_value=payload):
            out = data(call("github_file_read", {"repo": "o/a", "path": "src/main.cpp", "start_line": 5, "end_line": 8}))
        self.assertEqual((out["start_line"], out["end_line"], out["total_lines"], out["truncated"]), (5, 8, 20, True))
        self.assertEqual(out["content"], "line 5\nline 6\nline 7\nline 8")

    def test_list_commits_returns_brief_commit_list(self):
        payload = json.dumps([
            {"sha": "abcdef1234567890", "html_url": "https://github.com/o/a/commit/abcdef", "author": {"login": "dev"}, "commit": {"message": "Fix crash\n\nDetails", "author": {"name": "Dev", "date": "2026-12-01T12:00:00Z"}}},
        ]).encode()
        with mock.patch.object(pr, "gh", return_value=payload) as gh:
            out = data(call("github_list_commits", {"repo": "o/a", "ref": "main", "limit": 5}))
        self.assertIn("sha=main", gh.call_args.args[0])
        self.assertEqual(out["commits"][0]["title"], "Fix crash")
        self.assertEqual(out["commits"][0]["author"], "dev")

    def test_write_tools_are_owner_only_and_protect_default_branches(self):
        member = server.Context("agent:worker-1", False, False, False)
        owner = server.Context("example-user", True, True, True)
        member_names = {t["name"] for t in server.list_tools({}, member)["tools"]}
        owner_names = {t["name"] for t in server.list_tools({}, owner)["tools"]}
        for name in ("github_branch_create", "github_file_write", "github_file_delete", "github_pr_create", "github_pr_comment"):
            self.assertNotIn(name, member_names)
            self.assertIn(name, owner_names)

        with mock.patch.object(pr, "gh", return_value=b'{"default_branch":"main"}'):
            for bad_branch in ("main", "master", "develop", "release/1.0"):
                err = call("github_file_write", {"repo": "o/a", "path": "README.md", "branch": bad_branch, "content": "hi", "message": "edit"})
                self.assertTrue(err["isError"], bad_branch)
                self.assertIn("protected branch", text(err))

    def test_branch_create_file_write_and_pr_create_flow(self):
        def fake_gh(path):
            if path == "/repos/o/a":
                return b'{"default_branch":"main"}'
            if path == "/repos/o/a/git/ref/heads/main":
                return b'{"object":{"sha":"1111111111111111111111111111111111111111"}}'
            if path.startswith("/repos/o/a/contents/docs/guide.md"):
                return b'{"type":"file","sha":"oldsha123"}'
            raise AssertionError(path)

        writes = []
        def fake_write(method, path, payload, as_legacy=False, repo=None):
            writes.append((method, path, payload, repo))
            if path.endswith("/git/refs"):
                return b'{"object":{"sha":"1111111111111111111111111111111111111111"}}'
            if "/contents/" in path:
                return b'{"content":{"path":"docs/guide.md","sha":"newsha456","html_url":"https://github.com/o/a/blob/agent/docs/guide.md"},"commit":{"sha":"commit789"}}'
            if path.endswith("/pulls"):
                return b'{"number":99,"title":"Update guide","draft":false,"html_url":"https://github.com/o/a/pull/99"}'
            if path.endswith("/comments"):
                return b'{"id":555,"html_url":"https://github.com/o/a/pull/99#issuecomment-555"}'
            return b"{}"

        with mock.patch.object(pr, "gh", side_effect=fake_gh), mock.patch.object(pr, "gh_write", side_effect=fake_write):
            b_out = data(call("github_branch_create", {"repo": "o/a", "branch": "agent/update-guide"}))
            self.assertTrue(b_out["created"])
            f_out = data(call("github_file_write", {"repo": "o/a", "path": "docs/guide.md", "branch": "agent/update-guide", "content": "# Guide\n", "message": "Update guide"}))
            self.assertTrue(f_out["saved"])
            self.assertEqual(writes[1][2]["sha"], "oldsha123")
            p_out = data(call("github_pr_create", {"repo": "o/a", "title": "Update guide", "head": "agent/update-guide", "body": "Docs update"}))
            self.assertEqual(p_out["number"], 99)
            c_out = data(call("github_pr_comment", {"repo": "o/a", "number": 99, "body": "Ready for review"}))
            self.assertTrue(c_out["commented"])


if __name__ == "__main__":
    unittest.main()
