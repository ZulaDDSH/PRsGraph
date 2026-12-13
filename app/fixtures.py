import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ["REPOS"] = "o/a,o/b"
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pr-review-test-"))
os.environ["ALLOWED_USERS"] = "nomad"
os.environ["REVIEW_ISOLATION"] = "off"
os.environ["AUTO_SETTLE"] = "0"
os.environ["SETTINGS_OWNERS"] = "nomad"

import blocking
import mcp_core as core
import mcp_http
import mcp_linear
import mcp_models
import pr_review as pr

SECRET = "proxy" + "-secret-value"
TOKENS = {name: "ghp_" + name.ljust(36, "x") for name in ("owner", "other", "member", "outsider", "pending", "noscope", "badtoken")}
LOGINS = {"owner": "Boss", "other": "Other", "member": "alice", "outsider": "mallory", "pending": "newbie", "noscope": "scopeless"}
MEMBERSHIP = {"member": (200, {"state": "active"}), "outsider": (404, {"message": "Not Found"}), "pending": (200, {"state": "pending"}), "noscope": (403, {"message": "scope"})}
FULL_SCOPES = "gist, read:org, repo, workflow"
LINEAR_KEY = "lin_api_TESTKEY0123456789abcdef"
ANTHROPIC_KEY = "sk-ant-" + "testkey0123456789abcdefgh"
OPENCODE_KEY = "oc_sk_TESTKEY1234567890"


class FakeGitHub:
    def __init__(self):
        self.calls, self.down, self.org_membership, self.teams, self.scopes = [], False, {}, {}, {}

    def __call__(self, path, token, seen=None):
        self.calls.append((path, token))
        if self.down:
            raise core.ToolError("the request failed: URLError")
        name = next((n for n, t in TOKENS.items() if t == token), None)
        if name not in LOGINS:
            return 401, {"message": "Bad credentials"}
        if path == "/user":
            scopes = self.scopes.get(name, FULL_SCOPES)
            if seen is not None and scopes is not None:
                seen["x-oauth-scopes"] = scopes
            return 200, {"login": LOGINS[name]}
        if "/teams/" in path:
            return self.teams.get(path, (404, {}))
        org = path.rsplit("/", 1)[-1]
        if (name, org) in self.org_membership:
            return self.org_membership[(name, org)]
        return MEMBERSHIP.get(name, (404, {}))


class FakeLinear:
    def __init__(self):
        self.calls, self.created = [], 0

    def __call__(self, query, variables=None):
        self.calls.append((query, variables))
        if "issueCreate" in query:
            self.created += 1
            return {"issueCreate": {"success": True, "issue": {"id": f"u{self.created}", "identifier": f"ENG-{100 + self.created}", "title": variables["i"]["title"],
                                                                "url": f"https://linear.app/x/issue/ENG-{100 + self.created}"}}}
        if "teams(first:1" in query:
            return {"teams": {"nodes": [{"id": "t1", "key": "ENG", "name": "Engineering"}]}}
        if "issueLabels" in query:
            return {"issueLabels": {"nodes": [{"id": "l1", "name": "Bug", "team": None}, {"id": "l2", "name": "Other", "team": {"key": "OPS"}}]}}
        if "issueUpdate" in query:
            return {"issueUpdate": {"success": True, "issue": {"identifier": "ENG-5", "title": variables["i"].get("title", "t"), "state": {"name": "Done"}}}}
        if "commentCreate" in query:
            return {"commentCreate": {"success": True, "comment": {"id": "c1", "url": "https://linear.app/c1"}}}
        if "workflowStates" in query:
            return {"workflowStates": {"nodes": [{"id": "s1"}] if variables["f"]["name"]["eqIgnoreCase"].lower() == "done" else []}}
        if "users(first:2" in query:
            return {"users": {"nodes": [{"id": "u9"}]}}
        if "viewer" in query:
            return {"viewer": {"id": "me1"}}
        if "comments(first:20)" in query:
            return {"issue": None if variables["id"] == "ENG-404" else {"identifier": "ENG-5", "title": "T", "description": "d" * 5000, "state": {"name": "Todo"}, "assignee": None, "team": {"key": "ENG"},
                              "labels": {"nodes": [{"name": "Bug"}]}, "comments": {"nodes": [{"body": "hi", "createdAt": "x", "user": {"name": "Ann"}}]}}}
        if "issue(id:$id)" in query:
            return {"issue": None if variables["id"] == "ENG-404" else {"id": "uuid-5", "identifier": "ENG-5", "title": "t", "team": {"id": "t1", "key": "ENG"}}}
        if "issues(filter" in query:
            return {"issues": {"nodes": [{"identifier": "ENG-1", "title": "Found", "state": {"name": "Todo"}}]}}
        if "teams(first:50" in query:
            return {"teams": {"nodes": [{"key": "ENG", "name": "Engineering", "id": "secret-id"}]}}
        raise AssertionError("unexpected query " + query)


class Base(unittest.TestCase):
    def setUp(self):
        pr.BLOCKS.clear()
        pr.BLOCK_ID.clear()
        pr.BLOCK.update(until=0.0, graphql=0.0)
        pr.QUOTAS.clear()
        for d in (pr.DETAILS, pr.CHECKS, pr.RUNNING, pr.activity.HEADS, pr.activity.FAILED):
            d.clear()
        pr.QUEUE.clear()
        pr.ENRICHED.update(key=None, at=0.0, rows=None)
        patcher = mock.patch.object(pr, "ENRICH_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        blocking.TRUSTED.clear()
        pr.pacing.SEEN.clear()
        pr.pacing.FORCED.clear()
        self.addCleanup(lambda: [pr.JOBS.get_nowait() for _ in range(pr.JOBS.qsize())])
        pr.PRS.update(at=0.0, data=[], errors={}, retry={}, limited=set())
        pr.SYNC.update(at=0.0)
        self.addCleanup(pr.QUEUE.clear)
        self.addCleanup(pr.RUNNING.clear)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(pr, "DATA", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)


class Env(Base):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.secrets = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"SECRETS_DIR": tmp.name, "SETTINGS_OWNERS": "nomad", "LINEAR_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENCODE_API_KEY": "", "META_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        for patcher in (mock.patch.object(pr, "SECRETS", self.secrets), mock.patch.object(pr, "OPENCODE_MODELS", {}), mock.patch.object(pr, "MODELS", pr.CLAUDE_MODELS)):
            patcher.start()
            self.addCleanup(patcher.stop)
        mcp_models.CALLS.clear()
        mcp_models.BY_CALLER.clear()

    def put(self, name, value):
        (self.secrets / name).write_text(value, encoding="utf-8")

    def linear(self):
        self.put("linear-api-key", LINEAR_KEY)
        fake = FakeLinear()
        patcher = mock.patch.object(mcp_linear, "graphql", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def opencode(self):
        self.put("opencode-api-key", OPENCODE_KEY)
        for patcher in (mock.patch.object(pr, "OPENCODE_MODELS", {"oc_kimi": "kimi-k3"}), mock.patch.object(pr, "MODELS", pr.CLAUDE_MODELS + ("oc_kimi",))):
            patcher.start()
            self.addCleanup(patcher.stop)


class Served(Env):
    def setUp(self):
        super().setUp()
        self.gh = FakeGitHub()
        self.put("proxy-secret", SECRET)
        self.clock = [1000.0]
        for patcher in (mock.patch.object(mcp_http, "github", self.gh), mock.patch.object(mcp_http, "NOW", lambda: self.clock[0]), mock.patch.object(pr, "SETTINGS_OWNERS", {"boss", "other"}),
                        mock.patch.object(pr, "read_secret", lambda name: SECRET if name == "proxy-secret" else ""), mock.patch.dict(os.environ, {"MCP_ORG": "", "MCP_TEAM": "", "MCP_CLIENT_HEADER": ""}),
                        mock.patch.object(pr, "ALLOWED_USERS", {"*"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        for state in (mcp_http.CACHE, mcp_http.RATE, mcp_http.CHECKS, mcp_http.RECHECKS, mcp_http.AGENT_CHECKS, mcp_http.CLIENTS, mcp_http.KNOWN):
            state.clear()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]

    def request(self, method="POST", body=None, token=None, headers=None, raw=None, secret=SECRET, path="/review/mcp"):
        sent = {"X-Review-Proxy": secret} if secret else {}
        if token:
            sent["Authorization"] = "Bearer " + TOKENS.get(token, token)
        sent.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, raw if raw is not None else json.dumps(body).encode() if body is not None else None, sent)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, resp, data

    def rpc(self, token, method, params=None, rid=1, **kw):
        message = {"jsonrpc": "2.0", "id": rid, "method": method, **({"params": params} if params is not None else {})}
        status, resp, data = self.request(body=message, token=token, **kw)
        return status, json.loads(data) if data else None

    def tool(self, token, name, args=None, **kw):
        status, out = self.rpc(token, "tools/call", {"name": name, "arguments": args or {}}, **kw)
        return status, out["result"] if status == 200 and "result" in out else out
