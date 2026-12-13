import base64
import hashlib
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import urllib.parse

import mcp_http
import mcp_oauth
import pr_review as pr


def _pkce_pair():
    verifier = "verifier_" + "a" * 40
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class McpOAuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        mcp_http.CACHE.clear()
        mcp_http.RATE.clear()
        self.p1 = mock.patch.object(pr, "DATA", self.data)
        self.p2 = mock.patch.object(pr, "SETTINGS_OWNERS", {"example-owner"})
        self.p3 = mock.patch.object(pr, "ALLOWED_USERS", {"example-owner", "sam"})
        self.p1.start()
        self.p2.start()
        self.p3.start()

    def tearDown(self):
        self.p3.stop()
        self.p2.stop()
        self.p1.stop()
        self.tmp.cleanup()

    def test_metadata_and_www_authenticate_challenge(self):
        headers = {"Host": "review.example.com", "X-Forwarded-Proto": "https"}
        prm = mcp_oauth.protected_resource_metadata(headers)
        asm = mcp_oauth.authorization_server_metadata(headers)
        self.assertEqual(prm["resource"], "https://review.example.com/review/mcp")
        self.assertEqual(prm["authorization_servers"], ["https://review.example.com"])
        self.assertEqual(asm["authorization_endpoint"], "https://review.example.com/review/oauth/authorize")
        self.assertEqual(asm["token_endpoint"], "https://review.example.com/review/oauth/token")
        self.assertIn("S256", asm["code_challenge_methods_supported"])
        ch_https = mcp_http.challenge(headers)["WWW-Authenticate"]
        self.assertIn('resource_metadata="https://review.example.com/.well-known/oauth-protected-resource/review/mcp"', ch_https)
        self.assertEqual(mcp_http.challenge({"Host": "127.0.0.1:8091"})["WWW-Authenticate"], 'Bearer realm="pr-review"')

    def test_dcr_pkce_authorize_token_and_refresh_flow(self):
        status, reg = mcp_oauth.register_dynamic({
            "client_name": "Gemini Web",
            "redirect_uris": ["https://gemini.google.com/oauth/callback"],
        })
        self.assertEqual(status, 201)
        cid = reg["client_id"]
        csec = reg["client_secret"]
        verifier, challenge = _pkce_pair()

        qs = urllib.parse.urlencode({
            "client_id": cid,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz123",
        })
        code, html_page = mcp_oauth.authorize_get(qs, "example-owner")
        self.assertEqual(code, 200)
        m = re.search(r'name="csrf_token" value="([^"]+)"', html_page)
        self.assertIsNotNone(m)
        csrf = m.group(1)

        form = urllib.parse.urlencode({
            "client_id": cid,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz123",
            "scope": "mcp",
            "resource": "",
            "csrf_token": csrf,
            "decision": "allow",
        }).encode("utf-8")
        headers = {"Host": "review.example.com", "X-Forwarded-Proto": "https"}
        status, loc, payload = mcp_oauth.authorize_post(form, headers, "example-owner")
        self.assertEqual(status, 302)
        parsed_loc = urllib.parse.urlsplit(loc)
        q = urllib.parse.parse_qs(parsed_loc.query)
        self.assertEqual(q["state"], ["xyz123"])
        self.assertEqual(q["iss"], ["https://review.example.com"])
        auth_code = q["code"][0]

        # Wrong PKCE verifier fails
        bad_body = urllib.parse.urlencode({
            "grant_type": "authorization_code",
            "code": auth_code,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "code_verifier": "wrong_verifier",
            "client_id": cid,
            "client_secret": csec,
        }).encode("utf-8")
        st, _ = mcp_oauth.token_exchange({"Content-Type": "application/x-www-form-urlencoded"}, bad_body)
        self.assertEqual(st, 400)

        # Re-issue code and exchange with valid verifier
        code, html_page = mcp_oauth.authorize_get(qs, "example-owner")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', html_page).group(1)
        form = urllib.parse.urlencode({
            "client_id": cid,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz123",
            "scope": "mcp",
            "resource": "",
            "csrf_token": csrf,
            "decision": "allow",
        }).encode("utf-8")
        _, loc, _ = mcp_oauth.authorize_post(form, headers, "example-owner")
        auth_code = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)["code"][0]

        ok_body = urllib.parse.urlencode({
            "grant_type": "authorization_code",
            "code": auth_code,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "code_verifier": verifier,
            "client_id": cid,
            "client_secret": csec,
        }).encode("utf-8")
        st, tok = mcp_oauth.token_exchange({"Content-Type": "application/x-www-form-urlencoded"}, ok_body)
        self.assertEqual(st, 200)
        self.assertTrue(tok["access_token"].startswith("prro_"))
        self.assertTrue(tok["refresh_token"].startswith("prrr_"))

        # Authenticate against mcp_http
        ctx = mcp_http.authenticate({"Authorization": f"Bearer {tok['access_token']}"})
        self.assertEqual(ctx.login, "example-owner")
        self.assertTrue(ctx.owner)
        self.assertTrue(ctx.linear)

        # Refresh token rotation
        ref_body = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "refresh_token": tok["refresh_token"],
            "client_id": cid,
            "client_secret": csec,
        }).encode("utf-8")
        st2, tok2 = mcp_oauth.token_exchange({"Content-Type": "application/x-www-form-urlencoded"}, ref_body)
        self.assertEqual(st2, 200)
        self.assertNotEqual(tok2["access_token"], tok["access_token"])
        # Old refresh token is single-use
        st3, _ = mcp_oauth.token_exchange({"Content-Type": "application/x-www-form-urlencoded"}, ref_body)
        self.assertEqual(st3, 400)

        # Deleting client revokes all issued access & refresh tokens
        self.assertIsNotNone(mcp_oauth.lookup_access_token(tok2["access_token"]))
        self.assertTrue(mcp_oauth.delete_client(cid))
        self.assertIsNone(mcp_oauth.lookup_access_token(tok2["access_token"]))

    def issue(self, login, owner, now):
        client, _ = mcp_oauth.create_client("c", confidential=False)
        with mcp_oauth.core.file_lock(mcp_oauth._path()):
            data = mcp_oauth._load_unlocked()
            tok = mcp_oauth._issue_tokens_unlocked(data, client["client_id"], login, owner, "mcp", now)
            mcp_oauth._save_unlocked(data)
        return client["client_id"], tok

    def refresh(self, cid, tok, now):
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": cid}).encode("utf-8")
        with mock.patch.object(mcp_oauth, "_now", return_value=now):
            return mcp_oauth.token_exchange({"Content-Type": "application/x-www-form-urlencoded"}, body)

    def test_tokens_follow_the_current_allow_list_and_owners_and_a_refresh_chain_ends(self):
        now = mcp_oauth._now()
        cid, tok = self.issue("example-owner", True, now)
        self.assertEqual(mcp_oauth.lookup_access_token(tok["access_token"]), ("example-owner", True))
        with mock.patch.object(pr, "SETTINGS_OWNERS", set()):
            self.assertEqual(mcp_oauth.lookup_access_token(tok["access_token"]), ("example-owner", False))
            status, again = self.refresh(cid, tok, now + 10)
            self.assertEqual(status, 200)
            self.assertEqual(mcp_oauth.lookup_access_token(again["access_token"]), ("example-owner", False))
        with mock.patch.object(pr, "ALLOWED_USERS", {"sam"}):
            self.assertIsNone(mcp_oauth.lookup_access_token(again["access_token"]))
            self.assertEqual(self.refresh(cid, again, now + 20)[0], 400)
        cid, tok = self.issue("sam", False, now)
        for step in range(1, 4):
            status, tok = self.refresh(cid, tok, now + step * 29 * 86400)
            self.assertEqual(status, 200)
        self.assertEqual(self.refresh(cid, tok, now + 91 * 86400)[0], 400)

    def test_redirect_addresses_are_parsed_and_the_consent_page_names_the_host(self):
        for bad in ("http://localhost:@evil.example/cb", "http://127.0.0.1:80@evil.example/cb", "http://evil.example/cb", "https://u@evil.example/cb",
                    "https://evil.example/cb#x", "ftp://localhost/cb", "https:///cb", "https://evil.com%2f.claude.ai/", "https://claude.ai%40evil.com/cb"):
            self.assertEqual(mcp_oauth.register_dynamic({"redirect_uris": [bad]})[0], 400, bad)
        for good in ("https://claude.ai/api/mcp/auth_callback", "http://localhost:6274/cb", "http://127.0.0.1/cb", "http://[::1]:9/cb"):
            self.assertEqual(mcp_oauth.register_dynamic({"redirect_uris": [good]})[0], 201, good)
        pages = {}
        for uri in ("https://claude.ai/cb", "http://localhost:6274/cb", "https://evil.example/cb"):
            _, reg = mcp_oauth.register_dynamic({"client_name": "Totally Claude", "redirect_uris": [uri]})
            qs = urllib.parse.urlencode({"client_id": reg["client_id"], "redirect_uri": uri, "response_type": "code",
                                         "code_challenge": _pkce_pair()[1], "code_challenge_method": "S256"})
            pages[uri] = mcp_oauth.authorize_get(qs, "example-owner")[1]
        self.assertIn("evil.example</code>", pages["https://evil.example/cb"])
        self.assertIn("Warning:", pages["https://evil.example/cb"])
        self.assertIn("claude.ai</code>", pages["https://claude.ai/cb"])
        self.assertNotIn("Warning:", pages["https://claude.ai/cb"])
        self.assertNotIn("Warning:", pages["http://localhost:6274/cb"])


if __name__ == "__main__":
    unittest.main()
